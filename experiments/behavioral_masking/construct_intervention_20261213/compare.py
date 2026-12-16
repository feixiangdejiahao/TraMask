"""Matched comparisons of directly triggered failures, by submission and repository."""

import argparse
from collections import defaultdict
from pathlib import Path
from statistics import mean

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import (
    ARMS,
    table,
)
from experiments.behavioral_masking.construct_transfer_20261212.groups import V4, rows
from research.construct_review_20261212.audit import interval

PAIRS = [
    ("real", "unpaired"),
    ("real", "shuffled"),
    ("unpaired", "shuffled"),
    ("real", "none_uniform"),
    ("unpaired", "none_uniform"),
    ("merged", "real"),
    ("full", "merged"),
    ("full", "real"),
    ("real", "r13"),
    ("full", "r13"),
]


def paired(cases, left, right):
    wins = [r["case"] for r in cases if r[left] and not r[right]]
    losses = [r["case"] for r in cases if r[right] and not r[left]]
    repos = defaultdict(list)
    for r in cases:
        repos[r["repo"]].append(r[left] - r[right])
    scores = [sum(s) / len(s) for s in repos.values()]
    sample = [{"repo": r["repo"], "v4": r[left], "v2": r[right]} for r in cases]
    return {
        "wins": wins,
        "losses": losses,
        "net": len(wins) - len(losses),
        "n_repos": len(scores),
        "repo_delta": mean(scores),
        "repo_ci95": interval(sample),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    meta = {r["case"]: r for r in rows(V4)}
    r13 = rows(
        Path(
            "results/behavioral_masking/20261212_construct_r13_review_r01/details/writers.tsv"
        )
    )
    records = {
        r["case"]: {
            "case": r["case"],
            "task": meta[r["case"]]["task"],
            "repo": meta[r["case"]]["repo"],
            "r13": int(r["r13"]),
        }
        for r in r13
    }
    totals = {}
    for arm in ARMS:
        run = args.batch / arm
        score = read_json(run / "score/summary.json")
        budget = read_json(run / "score/budget.json")
        assert sorted(records) == sorted(score["attempts_by_case"])
        reps = rows(run / "score/evidence.tsv")
        linked = 0
        for r in reps:
            s = r["case"]
            direct = r["judgment"] == "direct"
            records[s][arm] = int(direct)
            if direct:
                q = read_json(run / "plan/cases" / s / "selection.json")[
                    int(r["slot_rank"]) - 1
                ]
                origin = read_json(args.batch / "real/plan/cases" / s / "evidence.json")
                linked += any(
                    {p["A"], p["B"]} <= set(q["source_ids"]) for p in origin["links"]
                )
        info = {
            k: score[k]
            for k in (
                "direct_count",
                "text_only_count",
                "native_attempts",
                "max_attempts_per_case",
                "probes",
                "valid_both",
                "raw_differences",
            )
        }
        info.update(
            reference=score["reference_comparisons"].get("contrast", 0),
            direct_with_true_pair=linked,
            tokens=budget["usage"]["total_tokens"],
            static=budget["static_usage"]["total_tokens"],
            generation=budget["generation_usage"]["total_tokens"],
            meets_goal=budget["meets_goal"],
        )
        totals[arm] = info
    cases = list(records.values())
    table(args.out / "cases.tsv", cases)
    control = rows(args.batch / "sources/controls.tsv")
    clean = {r["case"] for r in control if not int(r["intact_2600"])}
    complete = {
        r["case"]
        for r in cases
        if all(
            (args.batch / a / "plan/cases" / r["case"] / "selection.json").exists()
            for a in ARMS
        )
    }
    summaries = {}
    for group, sample in (
        ("all", cases),
        ("plans_complete", [r for r in cases if r["case"] in complete]),
        ("plans_and_rewired", [r for r in cases if r["case"] in clean & complete]),
    ):
        summaries[group] = {
            "n": len(sample),
            "direct": {a: sum(r[a] for r in sample) for a in (*ARMS, "r13")},
            "comparisons": {f"{a}_vs_{b}": paired(sample, a, b) for a, b in PAIRS},
        }
    write_json(args.out / "summary.json", {"totals": totals, **summaries})
    print(totals)


if __name__ == "__main__":
    main()
