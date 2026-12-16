"""A contrast is an edit at a consumer in a witnessed execution context.

Locations are (use label, zero-based call index). The index names one call
occurrence, not an API. All text ranges refer to UTF-8 bytes in that use.
"""

import ast
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from functools import cached_property

from .anchors import _parser
from .consumption import Consumption, consumption_paths, route_window
from .control_flow import reachable_span
from .directed_index import _grammar
from .event_flow import _bindings, _origin, event_flow
from .native_results import result_paths, whole_result
from .observation_frontier import enclosing_branches
from .program_ranking import _terms
from .reference_observations import _primary_tree, segment_ranges


@dataclass(frozen=True)
class Edit:
    """A change at an input, an implicit binding or a whole call.

    before and after are operand expressions or operations, never verdicts.
    An absent input is represented by None. Every changed slot has a consumer.
    """

    before: str | None
    after: str | None
    observer: str
    # Byte range at the use that provides the baseline operand.
    span: tuple | None
    # For transplants, which distinct position in the other use receives it.
    destination: tuple | None = None

    def __post_init__(self):
        if self.before == self.after or not self.observer:
            raise ValueError("A contrast needs a change and an observation")


@dataclass(frozen=True)
class Contrast:
    at: tuple
    donor: tuple
    slot: str
    keep: str
    control: str
    variant: str
    read: str
    support: tuple = ()
    # The window includes the operation(s) that must still be live at the edit.
    window: tuple = ()
    delta: Edit = field(kw_only=True)
    # Set only by an exact two-site match to a source-level relation.
    proof: tuple | None = None
    # Observations needed to establish activation, never expected outcomes.
    requirements: tuple = field(default=(), kw_only=True)
    # Plausible substitutions between different named roles are not proved.
    assumption: str | None = field(default=None, kw_only=True)
    # The changed occurrence and the consumer of the change can differ.
    kind: str = field(default="input", kw_only=True)
    consumer: tuple | None = field(default=None, kw_only=True)
    conditions: tuple = field(default=(), kw_only=True)
    observation: Consumption | None = field(default=None, kw_only=True)
    whole_result: bool = field(default=False, kw_only=True)


class Uses:
    """Shared call and execution index. Resolve evidence once before searching."""

    def __init__(
        self,
        workspace,
        programs,
        sites,
        prior,
        issue,
        observed,
        *,
        syntax_key=None,
        issues=None,
    ):
        self.syntax_key = syntax_key
        self.issues = issues if issues is not None else []
        self.sites = sites
        self._python = {}
        self.python_scope_names = {}
        self._sources = {}
        self._excluded = {}
        self.request = _terms(issue)
        self.uses = {p["label"]: p for p in workspace["uses"]}
        indices = workspace["indices"] + workspace["neighbors"]
        self.ids = dict(zip(self.uses, indices))
        self.labels = {i: label for label, i in self.ids.items()}
        self.programs = programs
        self.raw = {k: programs[i]["text"].encode() for k, i in self.ids.items()}
        self.observed = {
            self.labels[i]: record for i, record in observed.items() if i in self.labels
        }
        self.roots = {}
        self.definitions = {}
        self.paths = {}
        self._schedules = {}
        self.contexts = {}
        self._fixed = {}
        self._declarations = {}
        self.calls = {}
        self.events = {}
        self.by_api = defaultdict(list)
        self.by_label = defaultdict(list)
        self.location = {}
        for label, i in self.ids.items():
            if not sites[i]["sites"]:
                continue
            root = self.root(label)
            excluded = [] if root.type in {"module", "program"} else None
            breaks = tuple(
                lo for lo, _ in segment_ranges(programs[i], self.raw[label]) if lo
            )
            bindings = _bindings(root, excluded=excluded, breaks=breaks)
            self.definitions[label] = bindings[0]
            profile = sites[i]
            inactive = set()
            if excluded:
                excluded.sort()
                self._excluded[label] = excluded
                filtered = []
                for j, call in enumerate(profile["sites"]):
                    if not reachable_span(excluded, call["range"]):
                        inactive.add(j)
                    reads = [
                        r
                        for r in call["possible_reads"]
                        if reachable_span(excluded, r["range"])
                    ]
                    filtered.append(dict(call, possible_reads=reads))
                profile = dict(profile, sites=filtered)
            flow = event_flow(
                programs[i],
                profile,
                root=root,
                bindings=bindings,
                syntax_key=syntax_key,
                inactive=inactive,
            )
            for j, (call, links) in enumerate(zip(profile["sites"], flow, strict=True)):
                if j in inactive:
                    continue
                at = label, j
                self.calls[at] = call
                self.events[at] = links
                self.by_api[call["api"]].append(at)
                self.by_label[label].append(at)
                self.location[label, tuple(call["range"])] = at

        # Preserve the actual receipt owner, even if upstream packaged it in
        # a different pair. Shared spelling alone is never a source link.
        self.relations = defaultdict(list)
        self.dependencies = defaultdict(list)
        self.orders = []
        self.joins = defaultdict(list)
        # Differences suggest where to compare two slices. They do not prove
        # the value flows that source_relations can establish.
        self.differences = defaultdict(list)
        names = (
            {programs[i]["id"]: label for label, i in self.ids.items()} if prior else {}
        )
        for pair in prior:
            left, right = names.get(pair.get("A")), names.get(pair.get("B"))
            if left and right and left != right:
                for diff in pair.get("context_differences", ()):
                    self.differences[left, right].append(
                        (diff["operation"], diff["target"], tuple(diff["ports"]))
                    )
            for r in pair["source_relations"]:
                receipt = r["receipt"]
                if "host_index" in receipt:
                    a, b = (
                        self.labels.get(receipt["host_index"]),
                        self.labels.get(receipt["donor_index"]),
                    )
                else:
                    a, b = names.get(pair["A"]), names.get(pair["B"])
                if a and b:
                    self.relations[a, b].append((r["atom"][0], r["target"], r["port"]))
                    if r["atom"][0] == "shared_state_wrapper_order":
                        self.orders.append((a, b, r))
            for f in pair.get("source_frames", ()):
                # Return-use receipts connect a producer to a consumer. They
                # do not establish that an input can be grafted into this call.
                if "returned_proposal_ref" in f:
                    continue
                a, b = names.get(pair["A"]), names.get(pair["B"])
                if a and b:
                    api = f["proposal"]["host_operation"]["api"]
                    self.relations[a, b].append((f["kind"], api, "input"))

        if prior:
            from .evidence_edges import connect

            connect(self, names, prior)

        # A prior difference is a hypothesis. Recheck its two producer →
        # input chains on these actual call occurrences, including nested calls.
        for (left, right), hypotheses in self.differences.items():
            common = {
                (op, target, port) for op, target, ports in hypotheses for port in ports
            }
            a = self._flows(left, common)
            b = self._flows(right, common)
            for edge, role in sorted(a.keys() & b.keys()):
                for host, donor in ((a, b), (b, a)):
                    # Keep sets of call occurrences rather than their Cartesian product.
                    for at in host[edge, role]:
                        self.joins[at].append((edge, donor[edge, role]))

    def reachable(self, at):
        """A line anchor without a call has no occurrence to disprove."""
        return at[1] is None or at in self.calls

    def live_range(self, label, span):
        return reachable_span(self._excluded.get(label, ()), span)

    def root(self, label):
        """A fragment with only imports may be needed even without indexed calls."""
        if label not in self.roots:
            use = (
                self.programs[self.ids[label]]
                if label in self.ids
                else self.uses[label]
            )
            self.roots[label] = (
                _parser(_grammar(use["path"])).parse(use["text"].encode()).root_node
            )
        return self.roots[label]

    def python_tree(self, label):
        """One parse per recovered program, preserving every original byte offset."""
        if label not in self._python:
            program = self.programs[self.ids[label]]
            try:
                self._python[label] = _primary_tree(program)
            except SyntaxError as error:
                self._python[label] = None
                self.issues.append(
                    {
                        "kind": "binding_parse_error",
                        "program": program["id"],
                        "line": error.lineno,
                        "reason": error.msg,
                    }
                )
        return self._python[label]

    def python_source(self, path, raw, issues):
        """Defaults and guards depend on the same submitted module."""
        key = path, raw
        if key not in self._sources:
            try:
                self._sources[key] = ast.parse(raw)
            except SyntaxError as error:
                self._sources[key] = None
                issues.append(
                    {
                        "kind": "guard_source_parse_error",
                        "path": path,
                        "line": error.lineno,
                        "reason": error.msg,
                    }
                )
        return self._sources[key]

    def declarations(self, label):
        """Local declaration shapes, with ambiguous names left unresolved."""
        if label not in self._declarations:
            declarations = {}
            for decl in self.roots[label].named_children:
                if decl.type == "decorated_definition":
                    decl = decl.child_by_field_name("definition")
                if (
                    decl
                    and decl.type
                    in {
                        "class_definition",
                        "class_declaration",
                        "type_alias_declaration",
                        "interface_declaration",
                    }
                    and (name := decl.child_by_field_name("name"))
                ):
                    declarations[name.text] = (
                        decl if name.text not in declarations else None
                    )
            self._declarations[label] = declarations
        return self._declarations[label]

    @cached_property
    def routes(self):
        return tuple(consumption_paths(self))

    @cached_property
    def reverse(self):
        from .observation_search import ReverseIndex

        return ReverseIndex(self)

    def schedule(self, path):
        if path not in self._schedules:
            self._schedules[path] = route_window(self, path)
        return self._schedules[path]

    @cached_property
    def routes_by_label(self):
        by_label = defaultdict(list)
        for path in self.routes:
            by_label[path.calls[0][0]].append(path)
        return by_label

    def _flows(self, label, wanted):
        flows = defaultdict(set)
        targets = {(target, slot) for _, target, slot in wanted}
        for at in self.by_label[label]:
            api = self.calls[at]["api"]
            for port, sources in self.events[at]["sources"].items():
                if (api, port) not in targets:
                    continue
                stack = list(sources)
                seen = set()
                while stack:
                    j = stack.pop()
                    if j in seen:
                        continue
                    seen.add(j)
                    p = label, j
                    edge = self.calls[p]["api"], api, port
                    if edge in wanted:
                        flows[edge, "producer"].add(p)
                        flows[edge, "consumer"].add(at)
                    for prev in self.events[p]["sources"].values():
                        stack.extend(prev)

        return flows

    def joins_at(self, edit):
        return sorted(
            {
                edge
                for edge, donors in self.joins.get(edit.at, ())
                if edit.donor in donors
            }
        )

    def text(self, label, span):
        return self.raw[label][slice(*span)].decode()

    def call(self, at):
        return self.text(at[0], self.calls[at]["range"])

    def operands(self, at):
        return {
            v["slot"]: self.text(at[0], v["range"]) for v in self.calls[at]["inputs"]
        }

    def origin(self, at, slot):
        span = next(p["range"] for p in self.calls[at]["inputs"] if p["slot"] == slot)
        operand = self.roots[at[0]].named_descendant_for_byte_range(*span)
        return operand, _origin(operand, self.definitions[at[0]])

    def fixed_call(self, at):
        """Preserve the values behind local aliases when comparing two histories."""
        if at not in self._fixed:
            self._fixed[at] = (
                self.call(at),
                tuple(
                    self.origin(at, arg["slot"])[1].text
                    for arg in self.calls[at]["inputs"]
                ),
                _context(self, at),
            )
        return self._fixed[at]

    def anchor(self, at):
        label, j = at
        out = {"use": label, "call": j}
        if j is not None:
            call = self.calls[at]
            out.update(api=call["api"], span=call["range"], **self.events[at])
            node = self.roots[label].named_descendant_for_byte_range(*call["range"])
            if node.type == "new_expression":
                out["construct"] = True
            if call["api"].endswith(".default"):
                callee = node.child_by_field_name(
                    "constructor" if out.get("construct") else "function"
                )
                if callee and callee.type == "identifier":
                    out["local_callee"] = callee.text.decode()
        return out

    def links(self, edit):
        if edit.at[1] is None:
            return []
        api = self.calls[edit.at]["api"]
        return [
            link
            for link in self.relations.get((edit.at[0], edit.donor[0]), ())
            if link[1] == api and link[2] in (edit.slot, "invocation", "input")
        ]

    def evidence(self, edit):
        """Keep source facts at their actual position in the proposed experiment."""
        positions = dict.fromkeys((edit.at, *edit.window, edit.consumer))
        for at in positions:
            for kind, role, peer in self.dependencies.get(at, ()):
                if (
                    peer in positions
                    or peer == edit.donor
                    or peer in edit.support
                    or role == "definition"
                    # An upstream argument edit retains the receiver of
                    # its consumer even if the setup is outside the window.
                    or (
                        kind == "return"
                        and role == "receiver"
                        and at == edit.consumer
                        and at != edit.at
                        and (
                            self.events[at]["receiver"] == peer[1]
                            or "receiver" in self.events[at].get("components", {})
                        )
                    )
                ):
                    yield {"at": at, "kind": kind, "role": role, "peer": peer}

    def operand(self, edit):
        """Locate the edited value inside the actual call, before rendering prose."""
        if edit.at[1] is None or edit.delta.span is None:
            return
        lo, hi = edit.delta.span
        for arg in self.calls[edit.at]["inputs"]:
            start, end = arg["range"]
            if not (arg["slot"].startswith("arg") and start <= lo < hi <= end):
                continue
            result = {"index": int(arg["slot"][3:])}
            node = self.roots[edit.at[0]].named_descendant_for_byte_range(lo, hi)
            if (node.start_byte, node.end_byte) != (lo, hi):
                return  # A substring is not the argument value.
            fields = []
            while (node.start_byte, node.end_byte) != (start, end):
                parent = node.parent
                if parent.type == "keyword_argument":
                    result["keyword"] = parent.child_by_field_name("name").text.decode()
                    node = parent
                elif (
                    parent.type == "pair"
                    and parent.child_by_field_name("value") == node
                ):
                    key = parent.child_by_field_name("key")
                    if (
                        key.type not in {"property_identifier", "string"}
                        or b"\\" in key.text
                    ):
                        return
                    fields.append(key.text.decode().strip("'\""))
                    node = parent.parent
                elif parent.type == "parenthesized_expression":
                    node = parent
                else:
                    return
            if fields:
                result["fields"] = fields[::-1]
            return result

    def path(self, edit, origin):
        host, donor = edit.at[0], edit.donor[0]
        support = [self.anchor(p) for p in edit.support]
        return {
            "origin": origin,
            **({"whole_result": True} if edit.whole_result else {}),
            "kind": edit.kind,
            "conditions": edit.conditions,
            "dependencies": list(self.evidence(edit)),
            "at": self.anchor(edit.at),
            **(
                {"operand": port}
                if edit.kind in {"input", "joint"} and (port := self.operand(edit))
                else {}
            ),
            "slot": edit.slot,
            "from_use": self.anchor(edit.donor),
            "support": support,
            "window": [self.anchor(p) for p in edit.window],
            "links": self.links(edit),
            "context_flows": self.joins_at(edit) if edit.at[1] is not None else [],
            "source_proof": edit.proof,
            "requirements": dict(edit.requirements),
            "edit": asdict(edit.delta),
            "executions": {
                label: self.observed[label]
                for label in dict.fromkeys([host, donor] + [p[0] for p in edit.support])
                if label in self.observed
            },
        }


def source_position(index, at):
    if at[0] not in index.ids:
        change = index.uses[at[0]]
        return (change["path"], 0, (), change["name"], change["text"])
    program = index.programs[index.ids[at[0]]]
    ranges = program.get("ranges", ())
    return (
        program["path"],
        ranges[0][0] if ranges else 0,
        tuple(index.calls[at]["range"]) if at[1] is not None else (),
        index.call(at) if at[1] is not None else "",
        program["id"],
    )


def _context(index, at):
    """Keep a guard, a previous use of a live value and a type operand distinct.

    A previous consumer is a possible state boundary, not proof of a write.
    Resolve only type definitions in this snippet. A bare variable name is
    insufficient to infer a type or a different owner.
    """
    if at[1] is None:
        return ()
    if at in index.contexts:
        return index.contexts[at]
    label, _ = at
    site = index.calls[at]
    node = index.roots[label].named_descendant_for_byte_range(*site["range"])
    guard = tuple(
        (expr.text.decode(), truth) for expr, truth in enclosing_branches(node)
    )
    versions = tuple(
        (slot, index.calls[label, i]["api"])
        for slot, i in sorted(index.events[at]["versions"].items())
    )
    types = []
    for entry in site["inputs"]:
        slot = entry["slot"]
        if not slot.startswith("arg"):
            continue
        expr, value = index.origin(at, slot)
        if expr.type == "identifier" and value.type == "identifier":
            decl = index.declarations(label).get(value.text)
            if decl and decl.end_byte <= value.start_byte:
                # This is a lexical shape cue, not a resolved type guarantee.
                types.append((slot, value.text.decode(), decl.type))
    context = guard, versions, tuple(types)
    index.contexts[at] = context
    return context


def position(raw, start):
    line = 1 + raw.count(b"\n", 0, start)
    column = start - raw.rfind(b"\n", 0, start)
    return f"L{line} byte column {column}"


def direct_paths(index, at):
    """First observation of an assigned result. Follow only straight-line copies."""
    return _observations(index, at)[0]


def native_whole_result(index, at):
    """Keep Go and Rust scalar arguments separate from field projections."""
    return index.roots[at[0]].type == "source_file" and whole_result(index, at)


def unchanged_at(index, at, offset):
    """A store through a live alias can precede the first recorded read."""
    _, stop = _observations(index, at)
    return stop is None or offset <= stop


def _observations(index, at):
    if at not in index.paths:
        if index.roots[at[0]].type == "source_file":
            index.paths.update(result_paths(index, at[0]))
        else:
            index.paths[at] = _paths(index, at)
    return index.paths[at]


def _paths(index, at):
    def expression(node):
        # These wrappers keep the same runtime object. Treat the result,
        # every alias, and every member access identically.
        while node.parent and node.parent.type in {
            "parenthesized_expression",
            "as_expression",
            "type_assertion",
            "satisfies_expression",
            "non_null_expression",
        }:
            node = node.parent
        return node

    site = index.calls[at]
    raw = index.raw[at[0]]
    root = index.roots[at[0]]
    call = root.named_descendant_for_byte_range(*site["range"])
    assignment = expression(call).parent
    copies = {"variable_declarator", "assignment", "assignment_expression"}
    if not assignment or assignment.type not in copies:
        return (), None
    target = assignment.child_by_field_name("name") or assignment.child_by_field_name(
        "left"
    )
    if not target or target.type != "identifier":
        return (), None
    definitions = index.definitions[at[0]]
    name = target.text.decode()
    paths = {}
    # Walk statements in this lexical block, skipping nested scopes. The first
    # write or method invocation can invalidate all projections of this result.
    statement = assignment
    while statement.parent and statement.parent.type not in {
        "program",
        "module",
        "block",
        "statement_block",
    }:
        statement = statement.parent
    following = statement.next_named_sibling
    while following:
        stack = [following]
        while stack:
            node = stack.pop()
            if not index.live_range(at[0], node.byte_range):
                continue
            if node.type in {
                "function_definition",
                "arrow_function",
                "function_declaration",
                "lambda",
                "function_expression",
                "class_definition",
                "class_declaration",
            }:
                continue
            if node.type == "identifier" and _origin(node, definitions) == call:
                owner = expression(node)
                suffix = b""
                while (
                    owner.parent
                    and owner.parent.start_byte == owner.start_byte
                    and owner.parent.type
                    in {
                        "member_expression",
                        "subscript_expression",
                        "attribute",
                        "subscript",
                    }
                ):
                    suffix += raw[owner.end_byte : owner.parent.end_byte]
                    owner = expression(owner.parent)
                use = owner.parent
                if (
                    use
                    and use.type == "expression_list"
                    and use.parent.type == "delete_statement"
                ):
                    return tuple(paths), node.start_byte
                if use and (
                    use.child_by_field_name("function") == owner
                    or use.type in {"update_expression", "delete_statement"}
                    or use.type == "unary_expression"
                    and use.children[0].type == "delete"
                ):
                    return tuple(paths), node.start_byte
                if use and use.type in copies | {
                    "augmented_assignment",
                    "augmented_assignment_expression",
                }:
                    left = use.child_by_field_name("name") or use.child_by_field_name(
                        "left"
                    )
                    if owner == left:
                        # Rebinding or shadowing a name leaves prior aliases
                        # intact. Its next use resolves at its own position.
                        if not suffix and use.type in copies:
                            continue
                        return tuple(paths), node.start_byte
                if re.fullmatch(rb"(?:\.[\w$]+|\[\d+\])+", suffix):
                    paths[name + suffix.decode()] = None
            stack.extend(reversed(node.named_children))
        following = following.next_named_sibling
    return tuple(paths), None
