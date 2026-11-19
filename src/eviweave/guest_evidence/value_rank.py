import re
from collections import defaultdict
from functools import cache

from ..guest_value_supply import guest_call, handler_supply, public_raising_calls
from ..material_io import content_digest as digest
from . import callback_forms as callbacks
from . import language as old
from .dispatch import resolved_flow


def rank(
    raw,
    programs,
    ports,
    signatures,
    sizes,
    issue,
    registry,
    language_branch,
    binds,
    pairs,
    sources,
):
    port_names = defaultdict(list)
    for key, port in ports.items():
        port_names[port["logical"]["declaration"]].append(key)
    new_ranges = {
        (r["program"], r["port"], tuple(r["range"])): r
        for r in raw
        if r["kind"] == "range_string_element"
    }
    raising = public_raising_calls(issue)

    @cache
    def tree(source):
        return old._parser(".go").parse(sources[source]["text"].encode()).root_node

    @cache
    def result_flow(source, module):
        return resolved_flow(tree(source), module, ports, signatures)

    @cache
    def table_inputs(mid):
        p = programs[mid]
        return {
            (r["port"], tuple(r["range"])): r
            for r in old.table_payloads(p, sources[p["source"]], ports, port_names)
        }

    def site(row, mid):
        source = row["source"]
        radius = tuple(row["range"])
        literal = tree(source).descendant_for_byte_range(*radius)
        meta = row
        if row.get("input_kind") == "range_table_field":
            meta = table_inputs(mid)[row["port"], radius]
        elif row.get("input_kind") == "range_string_element":
            meta = new_ranges[mid, row["port"], radius]
        if "call_range" in meta:
            return tree(source).descendant_for_byte_range(*meta["call_range"]), ports[
                row["port"]
            ]["logical"]["formal_position"]
        if literal.parent.type == "argument_list":
            return literal.parent.parent, literal.parent.named_children.index(literal)
        return None

    def observation(row, mid):
        located = site(row, mid)
        if not located:
            return None
        module = ports[row["port"]]["logical"]["module_package"]
        trace = result_flow(row["source"], module).observation(*located)
        if trace and all(
            any(a <= lo and hi <= b for a, b in programs[mid]["ranges"])
            for lo, hi in (x["range"] for x in trace)
        ):
            return trace
        return None

    callback_witnesses = {}
    failures = []
    for b in binds:
        if not callbacks.guest_calls(b["payload"]) or not sources[b["source"]][
            "path"
        ].endswith(".go"):
            continue
        p = programs[b["A"]]
        unit = tree(b["source"]).descendant_for_byte_range(*p["body_range"])
        if unit.type != "function_declaration":
            continue
        where = site(b, b["A"])
        if not where:
            continue
        call, position = where
        registrations = callbacks.registrations(unit)
        names = callbacks.guest_calls(b["payload"])
        rows = [
            r
            for r in registrations
            if r["key"] in names and r["registration"][1] <= call.start_byte
        ]
        active = {(r["env"], r["key"]): r for r in rows}
        for r in active.values():
            actual = re.fullmatch(r'panic\(("[^"\\]*")\)', r["panic_source"])
            if not actual:
                continue
            value = actual.group(1)
            evidence = handler_supply(b, set(), {r["key"]: value})
            module = ports[b["port"]]["logical"]["module_package"]
            flow = result_flow(b["source"], module)
            direct_results = flow.direct_environment(call, position, r["env"])
            obs = observation(b, b["A"])
            row = dict(
                binding=b,
                registration=r,
                producer_value=value,
                immediate_guest_flow=evidence,
                direct_runtime_env=direct_results,
                observation=obs,
            )
            if evidence and direct_results and obs:
                callback_witnesses[b["A"], b["port"], tuple(b["range"])] = row
            else:
                failures.append(row)
    offers = []
    groups = []
    for incumbent in language_branch:
        mid = incumbent["B"]
        br = incumbent["consumer"]
        name, arg = incumbent["unary"]
        group = {
            "consumer": name,
            "B": mid,
            "old_A": incumbent["A"],
            "B_input": br,
            "candidates": [],
        }
        groups.append(group)
        if not guest_call(br["payload"], name, arg):
            group["status"] = "consumer_is_not_whole_observed_unary_scalar"
            continue
        donor_obs = observation(br, mid)
        group["B_observation"] = donor_obs
        if not donor_obs:
            group["status"] = "donor_result_unresolved"
            continue
        feasible = []
        for pair in pairs:
            if pair["B"] != mid or pair["consumer"] != name:
                continue
            aid = pair["A"]
            candidate = {
                "A": aid,
                "complete_identity": digest({k: programs[pair[k]] for k in ("A", "B")}),
                "bindings": [],
            }
            group["candidates"].append(candidate)
            for b in binds:
                if b["A"] != aid or b["port"] != br["port"]:
                    continue
                if any(
                    call == name
                    for call, _ in old.payload_evidence(b["payload"], issue, registry)[
                        1
                    ]
                ):
                    continue
                callback = callback_witnesses.get((aid, b["port"], tuple(b["range"])))
                values = (
                    {callback["registration"]["key"]: callback["producer_value"]}
                    if callback
                    else {}
                )
                supply = handler_supply(b, raising, values)
                trace = observation(b, aid) if supply else None
                candidate["bindings"].append(
                    {"input": b, "supply": supply, "observation": trace}
                )
                if supply and trace:
                    order = (
                        aid != incumbent["A"],
                        supply["return_use"] != "bare",
                        sizes[aid] + sizes[mid],
                        digest({k: programs[pair[k]] for k in ("A", "B")}),
                        b["range"],
                    )
                    feasible.append((order, pair))
        if feasible:
            _, best = min(feasible, key=lambda entry: entry[0])
            group["chosen"] = best
            group["status"] = (
                "confirmed_incumbent" if best["A"] == incumbent["A"] else "replacement"
            )
            if group["status"] == "replacement":
                offers.append({k: best[k] for k in ("A", "B")})
        else:
            group["status"] = "no_closed_supply"
    return offers[:3], groups
