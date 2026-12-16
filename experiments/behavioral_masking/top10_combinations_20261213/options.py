"""Replay archived default and spelling contrasts without changing their operands."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json
from eviweave.probe import wrap_stage3_atomic_test
from eviweave.static_variations import _literal
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    LATER,
    TOP,
    archive,
    sources,
)
from experiments.behavioral_masking.top10_combinations_20261213.execute import (
    replay_frozen,
)
from experiments.behavioral_masking.upstream_alignment_20261213.compare import TRACE
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def align_spelling(pick):
    original = archive(TOP / "S066/portfolio/cases/S066/packages.json.gz")[
        pick["complete_identity"]
    ]
    later = archive(LATER / "S066/packages.json.gz")
    ((identity, pair),) = [
        (key, pair)
        for key, pair in later.items()
        if (pair[0]["id"], pair[1]["id"]) == (pick["A"], pick["B"])
    ]
    # Compare every field including text, paths, byte ranges and helper material.
    delta = {
        side: {k: [a[k], b[k]] for k in a.keys() | b.keys() if a[k] != b[k]}
        for side, a, b in zip("AB", original, pair, strict=True)
    }
    if set(delta["A"]) != {"carrier_ids", "agent_carrier_ids"} or delta["B"]:
        raise ValueError(delta)
    return identity, delta


def parser_spec(text, rel):
    setup, _ = text.split("function check(")
    imports, schema = setup.split("\n\n", 1)
    imports = imports.replace("'./src/", "'~/")
    (policy,) = map(_literal, rel["policy"])
    (arg,) = map(_literal, rel["input"])
    call = f"zod.{rel['method']}"
    read = f".{rel['observer']}({arg})"
    return {
        "imports": imports,
        "body": schema
        + f"""
function observe(input, parse) {{
  try {{
    return {{input, value: parse()}};
  }} catch (error) {{
    if (!error.issues) throw error;
    return {{input, error: error.name, issues: error.issues}};
  }}
}}
return {{rows:[
  observe("original", () => {call}({policy}){read}),
  observe("transferred", () => {call}(){read})
]}};
""",
    }


def spelling_spec(text, rel):
    lines = text.splitlines()
    (setup,) = [line for line in lines if line.startswith("const format:")]
    (expr,) = [
        line.strip().removeprefix("const result = ").removesuffix(";")
        for line in lines
        if line.strip().startswith("const result = ")
    ]
    before = f"{rel['option']}: '{rel['before']}'"
    if expr.count(before) != 1:
        raise ValueError(expr)
    changed = expr.replace(before, f"{rel['option']}: '{rel['after']}'")
    return {
        "imports": lines[0],
        "body": setup
        + f"""
return {{rows:[
  {{input:"original", value:{expr}}},
  {{input:"transferred", value:{changed}}}
]}};
""",
    }


def freeze(sid, slot):
    pairs = read_json(TRACE / sid / "evidence.json")["pairs"]
    rank, doc, pick, _, matches = next(sources(sid, pairs))
    source = LATER / sid / "match_relations.json.gz"
    identity = pick["complete_identity"]
    delta = {}
    if sid == "S066":
        identity, delta = align_spelling(pick)
        matches = archive(source)[identity]
        builder, origin = spelling_spec, "spelling_contrast"
    else:
        builder, origin = parser_spec, "default_contrast"
    (rel,) = [m["relation"] for m in matches if m["origin"] == origin]
    if rank != 1 or (rel["A"], rel["B"]) != (pick["A"], pick["B"]):
        raise ValueError(sid)
    probe = wrap_stage3_atomic_test(
        builder(doc["A"]["text"], rel),
        slot_dest=slot["files"][0]["destination"],
        slot_cmd=slot["command"],
    )
    if not probe["ok"]:
        raise ValueError(probe["reason"])
    return {
        "rank": rank,
        "identity": pick["complete_identity"],
        "later_identity": identity,
        "package_delta": delta,
        "source": str(source),
        "origin": origin,
        "relation": rel,
        "code": probe["code"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    ctx = load_delivered_only_context(["S019", "S066"])
    replay_frozen(
        args.out,
        {sid: freeze(sid, item["__delivered_slot__"]) for sid, item in ctx.items()},
    )
