"""Attach named failures to the overflow audit, after ranking only."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_paths_20261216.domain import ROOT

TARGETS = ROOT / "20261215_ecgc_all_outcomes_r03/targets.tsv"


def main(trial, out):
    meta = {r["key"]: r for r in read_rows(TARGETS)}
    full = read_rows(trial / "program.tsv")
    out.mkdir()
    tail = []
    for r in read_rows(trial / "rank.tsv"):
        if r["split"] != "external" or int(r["unique"]) <= 10:
            continue
        key = r["key"]
        task = meta[key]
        cases = read_json(Path(task["ctrf"]))["results"]["tests"]
        bad = [v["name"] for v in cases if v["status"] == "failed"]
        omitted = [v for v in full if v["key"] == key and int(v["post"]) == 0]
        assert len(omitted) == int(r["discarded"])
        kinds = Counter((v["operation"], v["slot"]) for v in omitted)
        tail.append(
            {
                "key": key,
                "model": r["model"],
                "task": task["task"],
                "dropped": len(omitted),
                "known_selected": r["known_selected"],
                "operation_and_slot": dict(kinds),
                "indices": [int(v["pre"]) for v in omitted],
                "trigger": task["trigger"],
                "observation": task["observation"],
                "failures": bad,
                "ctrf": task["ctrf"],
            }
        )
    save(out / "tail.tsv", tail)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
