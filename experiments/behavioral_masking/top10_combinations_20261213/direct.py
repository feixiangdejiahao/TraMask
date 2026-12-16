"""Paired restoration of concrete upstream expressions for every eligible Trace input."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.static_variations import concrete_edits
from experiments.behavioral_masking.construct_contrast_20261213.hints import (
    block,
    trial,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources
from experiments.behavioral_masking.top10_combinations_20261213.paired import requests


def variants(src, *, distinct):
    e = read_json(src / "evidence.json")
    edits = {}
    for p, doc, _, _, matches in sources(src.name, e["pairs"]):
        if "input_scope" in doc:
            continue
        lines = list(concrete_edits(doc["A"], matches))
        if lines:
            edits[str(p)] = lines
    if distinct:
        unique = {k: list(dict.fromkeys(v)) for k, v in edits.items()}
        if edits == unique:
            return None
        edits = unique
    if not edits:
        return None
    system, body = requests(src, [])["open"]
    old = block(e["hints"])
    if body.count(old) != 1:
        raise ValueError(src)
    extra = block({k: v + edits.get(k, []) for k, v in e["hints"].items()})
    return system, {"hints": body, "direct": body.replace(old, extra)}


def run(source, out, distinct):
    cases = {
        p.name: v
        for p in sorted((source / "plan/cases").iterdir())
        if (v := variants(p, distinct=distinct))
    }
    out.mkdir(parents=True)
    write_json(
        out / "protocol.json",
        {
            "cases": list(cases),
            "repeats": 3,
            "source": str(source),
            "scope": "Trace only",
        },
    )
    rows = []
    with ThreadPoolExecutor(12) as pool:
        jobs = []
        for i in range(1, 4):
            for j, (sid, (system, arms)) in enumerate(cases.items()):
                for arm in list(arms) if (i + j) % 2 else list(reversed(arms)):
                    d = out / str(i) / sid / arm
                    jobs.append((i, sid, arm, pool.submit(trial, d, system, arms[arm])))
        for i, sid, arm, job in jobs:
            row = {"repeat": i, "case": sid, "arm": arm, "error": job.result()}
            rows.append(row)
            print(row, flush=True)
    table(out / "requests.tsv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--distinct",
        action="store_true",
        help="Restrict comparison to inputs affected by deduplication",
    )
    args = parser.parse_args()
    run(args.source, args.out, args.distinct)
