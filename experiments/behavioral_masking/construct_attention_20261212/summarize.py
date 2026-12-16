"""Recover prompt groups after scoring sketches by number and case only."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_attention_20261212.execute_sketches import (
    RESEARCH,
    RUNS,
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    cases = defaultdict(dict)
    totals = defaultdict(Counter)
    for prefix, folder, ratings in RUNS:
        jobs = read_json(folder / "assignments.json")
        with (RESEARCH / ratings).open() as f:
            for i, (job, r) in enumerate(
                zip(jobs, csv.DictReader(f, delimiter="\t"), strict=True), 1
            ):
                sid, _rank, arm = job
                assert sid == r["case"] and r["id"] == f"{i:02d}"
                assert arm not in cases[sid]
                usage = read_json(folder / r["id"] / "proposal_response.json")["usage"]
                name = prefix + r["id"]
                cases[sid][arm] = name + ("+" if int(r["reached"]) else "-")
                totals[arm].update(
                    n=1,
                    reached=int(r["reached"]),
                    prompt=usage["prompt_tokens"],
                    completion=usage["completion_tokens"],
                    reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
                    tokens=usage["total_tokens"],
                )
    arms = ["direct_A", "direct_AB", "gap_A", "gap_AB", "edit_A", "edit_AB"]
    with (out / "per_case.tsv").open("w") as f:
        writer = csv.writer(f, delimiter="\t", lineterminator="\n")
        writer.writerow(["case", *arms])
        for sid in sorted(cases):
            writer.writerow([sid, *[cases[sid][a] for a in arms]])
    write_json(out / "summary.json", {a: totals[a] for a in arms})


if __name__ == "__main__":
    main()
