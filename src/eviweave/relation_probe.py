"""Project recorded upstream relationships for a fixed-pair construction experiment."""

import json
from itertools import chain

_TASK = """Make one compact executable experiment from two fragments A and B from the same repository. Find a combination gap: what remains undecided when a condition, use or read from one fragment meets the other? Prefer a specific observed interaction to a new unrelated feature. If a static match is provided, implement the change it describes faithfully, preserving the operands, receiver identity and timing. Check bindings against the code. A match can be incomplete or point to an unrelated operation. Fill only missing details. Do not invent expected results.

Keep an original/control and the smallest transferred variant. Observe both through the same public behavior, at the earliest distinguishing point. Keep the stimulus live. Record actual results, including errors. Do not copy expected values. Use real calls and setup, no assertions, no testing framework functions or nested tests. Rebase relative imports from the shown files to the destination. No imports of test files. Isolate each row from exceptions in the other row.

"""
# Historical experiments compare the two protocols on identical material.
SYSTEM = (
    _TASK
    + """Reply only as JSON {"change":"one sentence naming the exact change and read","imports":"top-level imports only","body":"unindented statements inside a function, ending with return"}. JS/TS body is inside an async function. Python body is inside a function. Return a JSON-serializable object with a rows array containing exactly two records. Each success is {"input":"original","phase":"observed","value":...} and each failure {"input":"original","phase":"setup" or "operation" or "read","error":"exception class and message"}. The second record has input "transferred". Keep the program short."""
)

OBSERVE = (
    _TASK
    + """A measurement can succeed even when the operation throws. Keep a small row-local snapshot. On an exception record its phase and message AND read the relevant surviving state immediately on that same object, before cleanup, retry or another operation. Do not repeat a call to obtain a reading. Record intermediate snapshots before later actions can overwrite them. Keep readings already obtained if a later read fails. For a nested read, save each parent first. Mark missing or undefined values explicitly and stop at the first unavailable parent. Never stringify an object or function just to compare its identity.

Reply only as JSON {"change":"one sentence naming the exact change and read","imports":"top-level imports only","body":"unindented statements inside a function, ending with return"}. JS/TS body is inside an async function. Python body is inside a function. Return {"rows":[originalRow,transferredRow]} with JSON-safe values. Label each row by "input" ("original" then "transferred"). Normal row: {"input":"original","phase":"observed","value":{...}}. On error use {"input":"transferred","phase":"operation","error":"exception class and message","value":{...}}. Use phase setup, operation or read for the first error. The value field holds the actual observations in either case. A missing field is an observation. Keep the code short."""
)


def instruction(row):
    return (
        f"KEEP  {row['keep']}\nCONTROL  {row['control']}\n"
        f"CHANGE  {row['variant']}\nREAD  {row['read']}"
    )


def _facts(data):
    """Omit archival identifiers and provenance trees, retaining recorded values."""
    if isinstance(data, dict):
        return {
            k: _facts(v)
            for k, v in data.items()
            if k
            not in {
                "source",
                "sha256",
                "owner_source",
                "provider_source",
                "program",
                "operator_evidence",
                "context_cells",
                "host_index",
                "donor_index",
                "profile",
            }
        }
    if isinstance(data, list):
        return [_facts(v) for v in data]
    return data


def _span(part, span):
    # Ranges here refer to the original source, not the joined fragment.
    a, b = span
    raw = part["text"].encode()
    at = 0
    for start, end in part["ranges"]:
        if start <= a <= b <= end:
            return raw[at + a - start : at + b - start].decode()
        at += end - start + 1
    return {"outside_fragment": span}


def _special(origin, rel, left):
    if origin == "condition_coverage":
        return {"lexical_anchors": rel["anchors"], "shared_operations": rel["common"]}
    if origin == "document_recursion":
        return [
            {k: w[k] for k in ("cell", "binding", "composed_schema")}
            for w in rel["witnesses"]
        ]
    if origin == "schema_local_choice":
        return rel["combination_edit"]
    if origin == "callable_reader":
        site = rel["host_site"]
        return {
            "port": rel["port"],
            "source_read": rel["source_read"],
            "donor_read": rel["donor_read"],
            "host_site": {
                k: left["text"].encode()[slice(*site[k])].decode()
                for k in ("wrapper", "value", "read")
            },
            "receiver": site["receiver"],
            "donor_evidence": rel["donor_evidence"],
        }
    if origin == "receiver_return":
        plan = rel["plan"]
        return {
            "normal_side": "A" if plan["normal"] == left["id"] else "B",
            **{k: v for k, v in plan.items() if k not in ("normal", "exceptional")},
        }
    if origin == "declared_member":
        return [
            {
                "local": v["local"],
                "owner": v["owner"],
                "calls": [c["method"] for c in v["calls"]],
            }
            for v in rel["bindings"]
        ]
    return {
        k: v for k, v in rel.items() if k not in {"A", "B", "size", "pairs", "rank"}
    }


def _link(link, left, right):
    receipt = link["receipt"]
    key = link["atom"][0]
    if key == "shared_state_wrapper_order":
        order = {}
        for side, part in (("host", left), ("donor", right)):
            ranges = receipt[side]
            fields = ["create_range", "transition_range", "receiver_action_range"]
            if "read" in ranges:
                fields.append("read")
            order[side] = {
                k: _span(part, ranges[k])
                for k in sorted(fields, key=lambda k: ranges[k][0])
            }
        return order
    if key == "recursive_scalar_handoff":
        return receipt["links"]
    if key == "state_guard_observation":
        return {
            "atom": link["atom"],
            **{
                k: [r["range"] for r in receipt[k]]
                for k in ("A_write", "A_observation", "B_guard", "B_production")
            },
        }
    # The ranked atom, target and port are common to every relation.
    # Only a definition witness guarantees an API on its own receipt.
    match = {"atom": link["atom"], "target": link["target"], "slot": link["port"]}
    if key == "source_definition":
        match["api"] = receipt["api"]
    elif key == "source_caller":
        match["A_call"] = _span(left, receipt["A_call"]["range"])
        match["B_call"] = _span(right, receipt["B_call"]["range"])
        match["shared_definition"] = receipt["shared_definition"]["name"]
    elif key == "state_consumer_plan":
        # The rest of this atom contains entire per-operation profiles.
        match["atom"] = link["atom"][:3]
        material = receipt["material"]
        match["donor_configuration"] = material["donor_configuration"]
        match["shared_typed_fields"] = material["shared_typed_fields"]
    return match


def _frames(frames, left, right):
    nodes = {}
    edits = []
    for frame in frames:
        proposal = frame["proposal"]
        edit = proposal["edit"]
        ids = []
        for field, part, side in (
            ("replacement", left, "A"),
            ("donor_parent", right, "B"),
            ("hole", right, "B"),
        ):
            span = edit[field]["range"]
            key = f"{side}:{span[0]}-{span[1]}"
            # InputContext receipts use byte offsets in the joined program.
            # Only source_ranges refer to the original file.
            raw = part["text"].encode()
            if not 0 <= span[0] < span[1] <= len(raw):
                raise ValueError(
                    f"Graft coordinate outside the selected program: {key}"
                )
            nodes[key] = raw[slice(*span)].decode()
            ids.append(key)
        edits.append(
            {
                "operation": proposal["host_operation"]["api"],
                "replacement": ids[0],
                "parent": ids[1],
                "hole": ids[2],
                "preserved_observer_ranges": [
                    v["range"] for v in proposal["preserved_observer_receipts"]
                ],
            }
        )
    return {"nodes": nodes, "edits": edits}


def relation_record(origin, rel, left, right, contexts):
    if origin != "same_operation_and_source_connections":
        return {origin: _facts(_special(origin, rel, left))}
    if rel["source_frames"]:
        return {"input_context_graft": _frames(rel["source_frames"], left, right)}
    if rel["source_relations"]:
        rows = [_facts(_link(link, left, right)) for link in rel["source_relations"]]
        return {
            "source_relations": list(
                {json.dumps(v, sort_keys=True): v for v in rows}.values()
            )
        }
    return {"context_differences": contexts}


def prompt(pair, attachments, destination, runner, relation):
    blocks = [f"Destination: {destination} ({runner})"]
    for side, part in zip("AB", pair, strict=True):
        blocks.append(f"{side} {part['path']} {part['name']}\n{part['text']}")
    for part in chain.from_iterable(p["parts"] for p in pair):
        excerpts = attachments[part["source"]]["excerpts"]
        for v in excerpts:
            if v["range"] in part["ranges"]:
                blocks.append(
                    f"Source {attachments[part['source']]['path']}\n{v['text']}"
                )
    if relation is not None:
        blocks.append(
            "STATIC MATCH\n"
            + json.dumps(relation, separators=(",", ":"), ensure_ascii=False)
        )
    return "\n\n".join(blocks)
