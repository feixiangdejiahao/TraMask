"""Paired delivery-level analysis of two measured runs and the historical R13 scores."""

import argparse
from pathlib import Path
from statistics import mean, median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM


def by_case(path):
    rows = read_rows(path)
    entries = {r["case"]: r for r in rows}
    assert len(rows) == len(entries)
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    old = RESULTS_BM / "20261213_construct_default_r01"
    historical = RESULTS_BM / "20261213_score_recheck_r01/r13/real/score/evidence.tsv"
    timing = [by_case(d / "timing/cases.tsv") for d in (old, args.run)]
    scores = {
        "R13": by_case(historical),
        "default": by_case(old / "score/evidence.tsv"),
        "new": by_case(args.run / "score/evidence.tsv"),
    }
    cases = sorted(timing[0])
    for rows in (*timing, *scores.values()):
        assert sorted(rows) == cases
    overhead = {}
    for k in ("plan_s", "gen_s", "with_shared_s"):
        diffs = [float(timing[0][sid][k]) - float(timing[1][sid][k]) for sid in cases]
        overhead[k] = {
            "mean_saving_s": mean(diffs),
            "median_saving_s": median(diffs),
            "faster": sum(d > 0 for d in diffs),
        }
    # S030 had no planning output in the original run. Keep all deliveries in
    # the primary statistics and state both-arm completion separately.
    complete = [s for s in cases if all(int(t[s]["attempts"]) for t in timing)]
    paired = {}
    for label in ("R13", "default"):

        def hits(name):
            return {s for s, row in scores[name].items() if row["judgment"] == "direct"}

        before, now = hits(label), hits("new")
        paired[label] = {
            "common": len(before & now),
            "new": sorted(now - before),
            "lost": sorted(before - now),
            "lost_without_attempt": sorted(
                s for s in before - now if int(timing[1][s]["attempts"]) == 0
            ),
        }
    rows = []
    for s in cases:
        mark = scores["new"][s]
        case = args.run / "plan/cases" / s
        evidence = read_json(case / "evidence.json")
        questions = read_json(case / "selection.json")
        candidates = (
            read_json(case / "suggestions.json")
            if (case / "suggestions.json").exists()
            else []
        )
        used = {i for q in questions if "invalid" not in q for i in q["row_ids"]}
        assert len(used) <= len(candidates)
        rows.append(
            {
                "case": s,
                **{name: v[s]["judgment"] for name, v in scores.items()},
                "reference": mark["comparison"],
                "slot": mark["slot_rank"],
                "prior_s": float(timing[0][s]["with_shared_s"]),
                "new_s": float(timing[1][s]["with_shared_s"]),
                "plan_s": float(timing[1][s]["plan_s"]),
                "gen_s": float(timing[1][s]["gen_s"]),
                "attempts": int(timing[1][s]["attempts"]),
                "admitted": int(timing[1][s]["admitted"]),
                "pairs": len(evidence["pairs"]),
                "with_hints": sum(bool(v) for v in evidence["hints"].values()),
                "check_blocks": len(evidence["check_blocks"]),
                "candidates": len(candidates),
                "selected_candidates": len(used),
                "unbound_candidates": sum(
                    not r["pair"] and not r["check"] for r in candidates
                ),
                "mechanism": mark["mechanism"],
                "receipt": mark["receipt"],
            }
        )
    summary = {
        "paired_direct": paired,
        "savings": overhead,
        "both_attempted": len(complete),
        "both_attempted_s": [
            mean(float(t[s]["with_shared_s"]) for s in complete) for t in timing
        ],
        "both_attempted_direct": {
            label: sum(rows_[s]["judgment"] == "direct" for s in complete)
            for label, rows_ in scores.items()
        },
        "total": {
            k: sum(r[k] for r in rows)
            for k in (
                "pairs",
                "with_hints",
                "check_blocks",
                "candidates",
                "selected_candidates",
                "unbound_candidates",
            )
        },
        "runs": [read_json(d / "report/summary.json")["run"] for d in (old, args.run)],
    }
    args.out.mkdir(parents=True)
    table(args.out / "cases.tsv", rows)
    write_json(args.out / "summary.json", summary)


if __name__ == "__main__":
    main()
