"""Compare four sets of same-cause adjudications without sharing any labels."""

import argparse
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.compare import (
    paired,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_transfer_20261212.groups import rows

BASE = Path("results/behavioral_masking")
FULL = BASE / "20261213_construct_p0_n37_r02"
OLD = BASE / "20261213_score_recheck_r01/r13/real"


def fixed_costs(run):
    """Compare the same planned question and turn only when both returned."""
    original = Path(read_json(run / "plan/plan.json")["original"]).parent
    fields = ["prompt", "reasoning", "other_output", "total"]

    def breakdown(path):
        usage = read_json(path)["usage"]
        reasoning = usage["completion_tokens_details"]["reasoning_tokens"]
        return {
            "prompt": usage["prompt_tokens"],
            "reasoning": reasoning,
            "other_output": usage["completion_tokens"] - reasoning,
            "total": usage["total_tokens"],
        }

    matched = []
    for new in sorted(
        run.glob("gen/cases/*/agentic_construct/exec/*/agent/turn_01_response.json")
    ):
        before = breakdown(original / new.relative_to(run))
        after = breakdown(new)
        matched.append(
            {
                "case": new.parts[-6],
                "slot": int(new.parts[-3].split("_")[1]),
                **{key: after[key] - before[key] for key in fields},
            }
        )
    return matched, {
        "matched": len(matched),
        "difference": {k: sum(r[k] for r in matched) for k in fields},
        "median_difference": {k: median(r[k] for r in matched) for k in fields},
        "increases": {k: sum(r[k] > 0 for r in matched) for k in fields},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixed", type=Path)
    parser.add_argument("replan", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    cases = {
        r["case"]: {k: r[k] for k in ("case", "task", "repo")}
        for r in rows(FULL / "comparison/cases.tsv")
    }
    summary = {}
    versions = {
        "r13": OLD,
        "previous_full": FULL,
        "fixed": args.fixed,
        "replan": args.replan,
    }
    for version, root in versions.items():
        evidence = {r["case"]: r for r in rows(root / "score/evidence.tsv")}
        assert evidence.keys() == cases.keys()
        budget = read_json(root / "score/budget.json")
        labels = Counter(q["judgment"] for q in evidence.values())
        assert labels["direct"] == budget["direct_count"]
        for sid, r in evidence.items():
            cases[sid][version] = int(r["judgment"] == "direct")
            cases[sid][version + "_slot"] = r["slot_rank"]
            cases[sid][version + "_label"] = r["judgment"]
            cases[sid][version + "_mechanism"] = r["mechanism"]
        summary[version] = {
            "labels": labels,
            "reference": budget["reference_comparisons"],
            "tokens": budget["usage"]["total_tokens"],
            "missing": budget["requests_without_usage"],
            "attempts": budget["native_attempts"],
            "slots": budget["slot_counts"],
            "within_slots": budget["within_slots"],
            "within_budget": budget["within_budget"],
        }
        if version in ("fixed", "replan"):
            usage = Counter()
            for record in rows(root / "score/slots.tsv"):
                usage[record["case"]] += int(record["total_tokens"])
            for sid, row in cases.items():
                plan = root / "plan/cases" / sid
                row[version + "_tokens"] = usage[sid] + sum(
                    read_json(f)["usage"]["total_tokens"]
                    for f in plan.glob("*/response.json")
                )
            assert (
                sum(r[version + "_tokens"] for r in cases.values())
                == budget["usage"]["total_tokens"]
            )
            probes = rows(root / "rows/probes.tsv")
            direct = {
                r["evidence_id"] for r in evidence.values() if r["judgment"] == "direct"
            }
            events = read_json(root / "eval/graded_rows.json")
            assert len(probes) == len(events) == budget["slot_counts"]["admitted"]
            assert direct <= {r["evidence_id"] for r in events}
            summary[version].update(
                attempts_by_status=Counter(
                    q["align_status"]
                    for q in rows(root / "score/slots.tsv")
                    if q["attempts"] == "1"
                ),
                all_rows_reported=sum(
                    bool(q["D0"]) and "unreported" not in q["D0"].split(",")
                    for q in probes
                ),
                reported=Counter(q["D0_kind"] for q in probes),
                direct_row_types=Counter(
                    q["D0_kind"] for q in probes if q["evidence_id"] in direct
                ),
                equal_replays=sum(e["reproduced_delivered"] is True for e in events),
                direct_replay_differences=[
                    e["case"]
                    for e in events
                    if e["evidence_id"] in direct and not e["reproduced_delivered"]
                ],
                differences=sum(e["obs_diff_deliv_vs_ref"] is True for e in events),
                sources=read_json(root / "audit/summary.json"),
                failed_plans=read_json(root / "plan/summary.json")["failures"],
            )
    records = list(cases.values())
    summary["paired"] = {
        left + "_vs_" + right: paired(records, left, right)
        for left, right in (
            ("fixed", "r13"),
            ("replan", "r13"),
            ("replan", "fixed"),
            ("fixed", "previous_full"),
            ("replan", "previous_full"),
        )
    }
    delta, summary["fixed_costs_vs_r13"] = fixed_costs(args.fixed)
    args.out.mkdir(parents=True)
    table(args.out / "matched_costs.tsv", delta)
    table(args.out / "cases.tsv", records)
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
