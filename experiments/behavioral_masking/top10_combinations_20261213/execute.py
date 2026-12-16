"""Replay two archived upstream edits, holding the input and observation fixed across snapshots."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.callable_result_edits import callable_reader_probe
from eviweave.contracts import typed_equal
from eviweave.probe import select_probe_event, wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    LATER,
    TOP,
    archive,
    sources,
)
from experiments.behavioral_masking.upstream_alignment_20261213.compare import TRACE
from research.v6_host_graft_20261206.case_inputs import (
    load_delivered_only_context,
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.exp_runtime import run_in_slot


def recursive_schema(material, pick):
    path = TOP / "S005/portfolio/cases/S005/recursive_schema_evidence.json.gz"
    (offer,) = [
        row
        for row in archive(path)["offers"]
        if (row["A"], row["B"]) == (pick["A"], pick["B"])
    ]
    (witness,) = [w for w in offer["witnesses"] if w["cell"][3] == "item"]
    host = witness["binding"]["host"]
    code = material["text"]
    raw = code.encode()
    leaf, nested = (
        raw[slice(*host[key])].decode() for key in ("stopped_range", "reached_range")
    )
    (original,) = [
        line.strip().removeprefix("const t = ")
        for line in code.splitlines()
        if line.strip().startswith("const t = jsonSchemaToType(")
    ]
    composed = json.dumps(witness["composed_schema"])
    body = f"""
function measure(input, build) {{
  let t;
  try {{
    t = build();
  }} catch (error) {{
    return {{input, phase: "construction", error: String(error)}};
  }}
  function read(fn) {{
    try {{ return {{value: fn()}}; }}
    catch (error) {{ return {{error: String(error)}}; }}
  }}
  return {{input, phase: "allows", leaf: read(() => {leaf}), nested: read(() => {nested})}};
}}
return {{rows: [
  measure("original", () => {original}),
  measure("transferred", () => jsonSchemaToType({composed}))
]}};
"""
    return {"imports": code.splitlines()[0], "body": body}, path, witness


def callable_reader(material, matches):
    (relation,) = [m["relation"] for m in matches if m["origin"] == "callable_reader"]
    edits = callable_reader_probe(material, relation)
    (imports,) = {header for header, _ in edits.values()}
    # Give each generated script its own scope and preserve the decoder's named errors.
    parts = ["const rows = [];"]
    for name, (_, script) in edits.items():
        parts.append(f"""
await (async () => {{
  const row = {{input: "{name}"}};
  function emit(arm, key, value) {{ row[key] = value; }}
  {script}
  rows.push(row);
}})();
""")
    parts.append("return {rows};")
    path = LATER / "S020/match_relations.json.gz"
    return {"imports": imports, "body": "\n".join(parts)}, path, relation


def freeze(sid, rank, slot):
    pairs = read_json(TRACE / sid / "evidence.json")["pairs"]
    _, doc, pick, _, matches = next(r for r in sources(sid, pairs) if r[0] == rank)
    if sid == "S005":
        spec, path, relation = recursive_schema(doc["A"], pick)
    else:
        spec, path, relation = callable_reader(doc["A"], matches)
    probe = wrap_stage3_atomic_test(
        spec, slot_dest=slot["files"][0]["destination"], slot_cmd=slot["command"]
    )
    if not probe["ok"]:
        raise ValueError(probe["reason"])
    return {
        "rank": rank,
        "identity": pick["complete_identity"],
        "source": str(path),
        "relation": relation,
        "code": probe["code"],
    }


def replay(directory, side, slot, code):
    native = run_in_slot(slot, side, code, directory / side, pool=None)
    event, status, _ = select_probe_event(native)
    return {"status": status, "event": event, "output": native["output"]}


def run(out):
    ranks = {"S005": 1, "S020": 2}
    ctx = load_delivered_only_context(list(ranks))
    probes = {
        sid: freeze(sid, rank, ctx[sid]["__delivered_slot__"])
        for sid, rank in ranks.items()
    }
    replay_frozen(out, probes)


def replay_frozen(out, probes):
    out.mkdir(parents=True)
    write_json(out / "frozen.json", probes)
    history, _ = load_evaluation_context()
    sides = ("delivered", "reference")
    with ThreadPoolExecutor(4) as pool:
        jobs = {
            (sid, side): pool.submit(
                replay, out / sid, side, slot_for(sid, side, history), probe["code"]
            )
            for sid, probe in probes.items()
            for side in sides
        }
        summary = {}
        for sid in probes:
            results = {side: jobs[sid, side].result() for side in sides}
            write_json(out / sid / "observation.json", results)
            if not all(
                r["status"] == "ok" and r["event"]["outcome"] == "returned"
                for r in results.values()
            ):
                raise ValueError(f"{sid} incomplete observation: {results}")
            d, r = (results[side]["event"]["value"]["rows"] for side in sides)
            differences = {}
            for label, left, right in zip(
                ("original", "transferred"), d, r, strict=True
            ):
                if left["input"] != label or right["input"] != label:
                    raise ValueError(f"{sid} misaligned {label}")
                differences[label] = not typed_equal(left, right)
            summary[sid] = {"delivered_vs_reference_differs": differences}
            print(sid, results, flush=True)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    run(parser.parse_args().out)
