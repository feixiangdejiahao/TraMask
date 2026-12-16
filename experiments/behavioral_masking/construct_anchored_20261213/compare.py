"""Paired changes on the same deliveries. No cross-run selection of programs."""

import argparse
from collections import Counter
from itertools import combinations
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.cross_version import (
    labels,
)
from experiments.behavioral_masking.construct_default_20261213.report import (
    profile,
    read_rows,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.score import CASES


def compare(roots, out):
    runs = {name: labels(root / "score") for name, root in roots.items()}
    hits = {
        name: {sid for sid, r in run.items() if r["judgment"] == "direct"}
        for name, run in runs.items()
    }
    stages = [{"run": name, **r} for name, root in roots.items() for r in profile(root)]
    rows = [
        {"case": sid, **{name: data[sid]["judgment"] for name, data in runs.items()}}
        for sid in CASES
    ]
    counts = {}
    for name, root in roots.items():
        counts[name] = dict(Counter(r["judgment"] for r in runs[name].values()))
        counts[name]["reference_contrast"] = sum(
            runs[name][sid]["comparison"] == "contrast" for sid in hits[name]
        )
        counts[name]["usage"] = read_json(root / "score/budget.json")["usage"][
            "total_tokens"
        ]
        assert counts[name]["usage"] == sum(
            r["tokens"] for r in stages if r["run"] == name
        )
        if name == "default":
            continue
        transfers = {
            r["case"]: r for r in read_rows(root / "verification/transfer.tsv")
        }
        for row in rows:
            t = transfers[row["case"]]
            row[name + "_fixed_slot"] = t["fixed_slots"]
            row[name + "_direct_slot"] = t["hit"]
        counts[name]["fixed_case_direct"] = sorted(
            s for s in hits[name] if transfers[s]["fixed_slots"]
        )
        counts[name]["chosen_fixed_direct"] = sorted(
            s for s in hits[name] if int(transfers[s]["fixed_hit"])
        )
    paired = {}
    for a, b in combinations(runs, 2):
        paired[f"{a}_to_{b}"] = {
            "both": sorted(hits[a] & hits[b]),
            "lost": sorted(hits[a] - hits[b]),
            "gained": sorted(hits[b] - hits[a]),
            "neither": sorted(set(CASES) - hits[a] - hits[b]),
        }
    out.mkdir(parents=True)
    table(out / "cases.tsv", rows)
    table(out / "stages.tsv", stages)
    write_json(
        out / "summary.json",
        {
            "sources": {k: str(p) for k, p in roots.items()},
            "counts": counts,
            "pairs": paired,
        },
    )
    print(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for k in ("default", "observed", "live", "out"):
        parser.add_argument(k, type=Path)
    args = parser.parse_args()
    compare(
        {"default": args.default, "observed": args.observed, "live": args.live},
        args.out,
    )
