"""Diagnostic coverage and paired repo bootstrap on the reused development cases."""

import argparse
import json
from collections import defaultdict
from itertools import combinations
from pathlib import Path
from statistics import mean

from research.construct_review_20261212.audit import interval, rows, table

V4 = Path("research/construct_review_20261212/recheck_r01/cases.tsv")
ARMS = ("real", "shuffled", "none")
PAIRS = (*combinations(ARMS, 2), ("real", "v4"))


def coverage(cases, key):
    groups = defaultdict(list)
    for case in cases:
        groups[case[key]].append(case)
    covered = {}
    summary = {"n": len(groups), "arms": {}, "paired": {}}
    for arm in (*ARMS, "v4"):
        rates = {k: mean(r[arm] for r in group) for k, group in groups.items()}
        covered[arm] = {k for k, rate in rates.items() if rate}
        summary["arms"][arm] = {
            "hit_any": len(covered[arm]),
            "mean_hit_fraction": mean(rates.values()),
        }
    for a, b in PAIRS:
        left, right = covered[a], covered[b]
        stats = {
            f"{a}_only": sorted(left - right),
            f"{b}_only": sorted(right - left),
            "net": len(left) - len(right),
        }
        if key == "repo":
            # The original audit calls its left/right score columns v4/v2.
            sample = [{"repo": r["repo"], "v4": r[a], "v2": r[b]} for r in cases]
            stats["mean_hit_fraction_delta"] = mean(
                mean(r[a] - r[b] for r in g) for g in groups.values()
            )
            stats["mean_hit_fraction_delta_ci95"] = interval(sample)
        summary["paired"][f"{a}_vs_{b}"] = stats
    return summary


def main(compare, out):
    source = rows(compare / "cases.tsv")
    baseline = rows(V4)
    if sorted(r["case"] for r in source) != sorted(r["case"] for r in baseline):
        raise ValueError("expected the same submissions as V4")
    old = {r["case"]: r for r in baseline}
    cases = []
    for row in source:
        ref = old[row["case"]]
        case = {k: ref[k] for k in ("case", "task", "repo", "old_split")}
        case["v4"] = int(ref["v4"])
        case.update({a: int(row[f"{a}_hit"]) for a in ARMS})
        case["fully_shuffled"] = int(row["fully_shuffled"])
        cases.append(case)

    summary = {
        "compare": str(compare),
        "baseline": str(V4),
        "diagnostic_only": "All cases including former holdout were used during development.",
    }
    for label, sample in (
        ("all", cases),
        ("fully_shuffled", [r for r in cases if r["fully_shuffled"]]),
    ):
        summary[label] = {k: coverage(sample, k) for k in ("case", "task", "repo")}
    summary["historical_split"] = {
        part: coverage([r for r in cases if r["old_split"] == part], "case")
        for part in ("dev", "former_holdout")
    }
    out.mkdir(parents=True)
    table(out / "cases.tsv", cases)
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("compare", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    main(args.compare, args.out)
