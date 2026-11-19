"""Select evidence by the new validation scenarios its concrete edits support."""

import ast
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .material_interfaces import InterfaceNames
from .uniform_material_selection import _freeze


@dataclass(frozen=True)
class Scenario:
    operation: tuple
    conditions: tuple
    observation: tuple


@dataclass(frozen=True)
class Edit:
    before: Scenario
    after: Scenario
    witness: tuple


def _slots(values):
    return tuple(sorted(values.items(), key=lambda row: row[0]))


def _owner(value):
    if not isinstance(value, tuple):
        return None
    if value and value[0] == "defined":
        return _owner(value[1])
    if value and value[0] == "definition":
        return _owner(value[-1])
    if value and value[0] == "call":
        return value[1]
    return None


def _receiver_instance(occurrence):
    providers = next((entry["operation_ranges"] for entry in occurrence["input_sources"]
                      if entry["slot"] == "receiver"), ())
    if providers:
        return _freeze(occurrence["scope"]), _freeze(providers)
    return None


class ScenarioIndex:
    def __init__(self, programs, projection, analyses, sources, submitted):
        self.programs = programs
        self.names = InterfaceNames(sources, submitted)
        self.by_operation = []
        self.receiver_sites = []
        for program, operations, analysis in zip(programs, projection["programs"], analyses, strict=True):
            by_operation = defaultdict(list)
            instances = defaultdict(list)
            receivers = defaultdict(list)
            for occurrence in analysis["occurrences"]:
                instances[occurrence["api"], occurrence["profile"]].append(occurrence)
                owner = _receiver_instance(occurrence)
                if owner is not None:
                    receivers[owner].append((occurrence["range"], occurrence["api"]))
            self.receiver_sites.append({key: sorted(rows) for key, rows in receivers.items()})
            for rows in operations.values():
                for row in rows:
                    op = self.operation(program, row)
                    for occurrence in instances[row["api"], row["profile"]]:
                        if tuple(occurrence["range"]) not in row["receipt"]["operation_ranges"]:
                            continue
                        later = receivers.get(_receiver_instance(occurrence), ())
                        scenario = self.frame(op, row, occurrence, sorted(later))
                        by_operation[op].append((scenario, row, occurrence))
            self.by_operation.append(dict(by_operation))

    def operation(self, program, row):
        api = row["api"]
        bound = self.names.interface(program, row)
        if bound is not None:
            return "interface", bound
        ports = dict(row["ports"])
        owners = {_owner(atom[1]) for atom in ports.get("receiver", ()) if atom[0] == "value"}
        if len(owners) == 1 and None not in owners:
            owner, = owners
            if owner.startswith("."):
                owner = (str(PurePosixPath(program["path"]).parent), owner)
            return "receiver", owner, api.rsplit(".", 1)[-1]
        if ports.get("callable"):
            return "callable", api, _freeze(ports["callable"])
        if not ports.get("receiver") and "." in api and not api.startswith("."):
            return "qualified_call", api
        return "local_call", program["path"], api

    @staticmethod
    def frame(op, row, occurrence, receiver_sites):
        ports = dict(row["ports"])
        condition = {slot: _freeze(atoms) for slot, atoms in ports.items()
                     if slot not in {"invocation", "result", "callable"} and atoms}
        observed = _freeze(ports.get("result", ()))
        start, stop = occurrence["range"]
        phases = set()
        for use in occurrence["observations"]:
            if use["range"] is None:
                continue
            low, high = use["range"]
            if low <= start and stop <= high:
                stages = "within", ()
            elif low >= stop:
                middle = tuple(api for (a, b), api in receiver_sites if stop <= a < b <= low)
                stages = "after", middle
            else:
                stages = "before", ()
            phases.add((use["kind"], *stages))
        observation = (observed, tuple(sorted(phases))) if observed and phases else ()
        return Scenario(op, _slots(condition), observation)

    def local(self, index):
        return ((scene, row, occurrence) for contexts in self.by_operation[index].values()
                for scene, row, occurrence in contexts if scene.observation)

    def from_explicit_frame(self, a, frame):
        op = self.operation(self.programs[a], frame)
        host = frame["receipt"]["host"]
        for scene, row, occurrence in self.by_operation[a].get(op, ()):
            if row["api"] == host["api"] and row["profile"] == host["profile"] and occurrence["range"] in host["operation_ranges"]:
                stages = self.receiver_sites[a].get(_receiver_instance(occurrence), ())
                after = self.frame(op, frame, occurrence, stages)
                if after.observation and after != scene:
                    yield Edit(scene, after, ("bound_input", occurrence["range"]))

    def propose(self, a, b):
        hosts, donors = self.by_operation[a], self.by_operation[b]
        for op in sorted(hosts.keys() & donors.keys(), key=repr):
            for before, row, host in hosts[op]:
                if not row["targets"]:
                    continue
                for donor, _, use in donors[op]:
                    own, supplied = dict(before.conditions), dict(donor.conditions)
                    changed = {}
                    for slot in sorted(own.keys() & supplied.keys()):
                        new = supplied[slot]
                        if slot == "receiver":
                            # The donor supplies setup; subsequent uses still
                            # belong to A's observation of the modified call.
                            new = tuple(fact for fact in new if fact[0] != "after") + tuple(
                                fact for fact in own[slot] if fact[0] == "after")
                            new = tuple(sorted(new, key=repr))
                        if new != own[slot]:
                            changed[slot] = new
                    anchor = (host["range"], use["range"])
                    if changed and before.observation:
                        after = Scenario(op, _slots(own | changed), before.observation)
                        yield Edit(before, after, ("joint_inputs", *anchor, tuple(sorted(changed))))
                    if donor.observation and donor.observation != before.observation:
                        lifecycle = self.receiver_sites[a].get(_receiver_instance(host), ())
                        later = tuple(api for (start, _), api in lifecycle if start >= host["range"][1])
                        if any(later[:len(stages)] != stages for _, _, stages in donor.observation[1]):
                            continue
                        after = Scenario(op, before.conditions, donor.observation)
                        yield Edit(before, after, ("observation", *anchor))


def file_input_edit(offer, host):
    operation = ("file_consumer", offer["api"], offer["slot"])
    observation = tuple(sorted({
        (obs["kind"], _freeze(obs["fields"])) for obs in offer["observations"]
    }, key=repr))
    if not observation:
        return None
    positions = {
        (r["marker"], r["marker_kind"], r["argument"], r["relation"],
         r["line_distance"], r["end_column"], r["marker_column"])
        for r in offer["positions"]
    }
    condition = {slot: _freeze(atoms) for slot, atoms in host["ports"]
                 if slot not in {"invocation", "result"}}
    before = Scenario(operation, _slots(condition), observation)
    condition[offer["slot"]] = (("file_input_shape", tuple(sorted(positions, key=repr))),)
    after = Scenario(operation, _slots(condition), observation)
    return Edit(before, after, ("read_and_observe", offer["observer"]))


def reference_edits(relation, donor_text):
    operation = ("consumer", _freeze(relation["consumer"]), relation["consumer_slot"])
    context = (("initial_call", _freeze(relation["first_method"])),
               ("initial_input", _freeze(relation["A_path"]["input_shape"])),
               ("commit_call", _freeze(relation["terminal_method"])))
    before = Scenario(operation, context, (("read_operation_result",),))
    for reference in relation["B_path"]["independent"]:
        start, end = reference["reference"]
        expression = ast.parse(donor_text[start:end].decode(), mode="eval")
        bindings = {}
        for node in ast.walk(expression):
            if isinstance(node, ast.Name):
                node.id = bindings.setdefault(node.id, "local_" + str(len(bindings)))
        after = Scenario(operation, context,
                         (("compare_with_independent_input", ast.dump(expression)),))
        yield Edit(before, after, ("independent_reference", (start, end)))


def order_by_coverage(offers, scenarios, history, budget=10, *, reference_order=(), distinct_B=False):
    """Return one stable prefix per budget, including zero-gain offers as ties."""
    ranked = {identity: rank for rank, identity in enumerate(reference_order)}
    covered = set(history)
    pending = {offer["complete_identity"]: offer for offer in offers}
    chosen, donors = [], set()
    while pending and len(chosen) < budget:
        def priority(identity):
            row = pending[identity]
            return (-len(scenarios[identity] - covered), ranked.get(identity, len(ranked)),
                    row["bytes"], identity)

        identity = min(pending, key=priority)
        offer = pending.pop(identity)
        b = offer["B"]
        if distinct_B and b in donors:
            continue
        chosen.append(identity)
        donors.add(b)
        covered.update(scenarios[identity])
    return chosen
