"""Compare static routes and registration checks on frozen uses and perturbations."""

import sys
from dataclasses import asdict
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.callback_types import CallbackCheck
from eviweave.combination_guidance import program_workspace
from eviweave.value_routes import value_routes
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data
from experiments.behavioral_masking.ecgc_order_20261216.perturb import (
    EDITS,
    ROOT,
    index_pair,
)


def examine(index, manifest):
    start = monotonic()
    checker = CallbackCheck(manifest)
    routes = list(value_routes(index, checker))
    return {
        "seconds": round(monotonic() - start, 3),
        "checks": checker.records,
        "kept": [
            {**asdict(e), "steps": [index.call(at) for at in e.window]} for e in routes
        ],
    }


def run(sid, refs):
    pool, ws, _, _, manifest, obs = data(FLOW, sid)
    programs, sites, prior, issue = (
        pool[k] for k in ("material", "sites", "prior", "issue")
    )
    index = Uses(
        program_workspace(ws, programs, sites), programs, sites, prior, issue, obs
    )
    report = {"expanded": examine(index, manifest)}
    records = {k: programs[v["index"]] for k, v in refs.items()}
    assert all(v["id"] == refs[s]["id"] for s, v in records.items())
    for name, side, before, after in [("pair", "A", "", "")] + EDITS[sid]:
        pair = {
            s: (
                r["path"],
                r["text"].replace(before, after) if s == side else r["text"],
                r["kind"],
            )
            for s, r in records.items()
        }
        if before:
            assert before in records[side]["text"]
        report[name] = examine(index_pair(issue, pair), manifest)
    return report


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir()
    all_refs = read_json(ROOT / "20261216_ecgc_order_perturb_r01/perturb.json")
    for key in ("S005", "S020"):
        records = run(key, all_refs[key]["sources"])
        write_json(out / (key + ".json"), records)
        print(
            key,
            {
                k: (len(r["kept"]), [(e["host"], e["status"]) for e in r["checks"]])
                for k, r in records.items()
            },
            flush=True,
        )
