"""Compare independently scored one-request suites on identical upstream evidence."""

import argparse
from collections import Counter
from itertools import combinations
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_reuse_20261214.compare import (
    observations,
    paired_changes,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save


def describe(run, base):
    cases, scores, _ = observations(run)
    verified = read_json(run / "verification/summary.json")
    budget = read_json(run / "score/budget.json")
    if verified["method"] != "grounded_suite" or not verified["default_effort"]:
        raise ValueError(f"Expected a default-effort suite in {run}")
    by_case = {}
    for sid, case in cases.items():
        folder = Path("plan/cases") / sid
        if read_json(run / folder / "evidence.json") != read_json(
            base / folder / "evidence.json"
        ):
            raise ValueError(f"Different upstream evidence in {run} for {sid}")
        usage_path = run / folder / "design/usage.json"
        reason = output = None
        if usage_path.exists():
            usage = read_json(usage_path)["usage"]
            reason = usage["completion_tokens_details"]["reasoning_tokens"]
            output = usage["completion_tokens"] - reason
        by_case[sid] = {
            "case": sid,
            "run": run.name,
            "reported_reasoning": reason,
            "other_completion": output,
            "generation_failure": int(sid in verified["plan_failures"]),
            "admitted": int(case["admitted"]),
            "stable_difference": int(case["stable_difference"]) > 0,
            "direct": int(scores[sid]["judgment"] == "direct"),
            "judgment": scores[sid]["judgment"],
            "mechanism": scores[sid]["mechanism"],
        }
    records = list(by_case.values())
    if sum(r["direct"] for r in records) != budget["direct_count"]:
        raise ValueError(f"Direct labels disagree with the frozen budget in {run}")
    summary = {
        "model": verified["model"],
        "reported_tokens": budget["usage"]["total_tokens"],
        "missing_receipts": budget["requests_without_usage"],
        "reported_reasoning": sum(
            r["reported_reasoning"]
            for r in records
            if r["reported_reasoning"] is not None
        ),
        "other_completion": sum(
            r["other_completion"] for r in records if r["other_completion"] is not None
        ),
        "generation_failure": [r["case"] for r in records if r["generation_failure"]],
        "zero_admitted": [r["case"] for r in records if not r["admitted"]],
        "judgments": Counter(r["judgment"] for r in records),
        "among_stable_differences": Counter(
            r["judgment"] for r in records if r["stable_difference"]
        ),
    }
    return by_case, summary


def compare(runs, out):
    records, summaries, deltas = {}, {}, {}
    for run in runs:
        records[run], summaries[run.name] = describe(run, runs[0])
    for before, after in combinations(runs, 2):
        old, new = records[before], records[after]
        changes = paired_changes(
            [
                {"case": sid, "change": new[sid]["direct"] - old[sid]["direct"]}
                for sid in old
            ]
        )
        changes["gains_from_zero_admitted"] = [
            sid for sid in changes["gains"] if not old[sid]["admitted"]
        ]
        changes["losses_to_zero_admitted"] = [
            sid for sid in changes["losses"] if not new[sid]["admitted"]
        ]
        deltas[f"{before.name} -> {after.name}"] = changes
    out.mkdir(parents=True)
    save(out / "cases.tsv", [r for d in records.values() for r in d.values()])
    write_json(out / "summary.json", {"runs": summaries, "paired": deltas})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    compare(args.runs, args.out)
