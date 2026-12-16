"""Recompute Construct wall time, per-stage request latency and charged tokens.

Wall time includes planning, the hand-off, program generation and D0. HTTP
durations overlap. Missing reasoning breakdowns leave billed totals intact.
"""

import argparse
import csv
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_transfer_20261212.costs import (
    BILLED,
    TOKENS,
)

ROOT = Path(__file__).resolve().parents[3] / "results/behavioral_masking"
BASELINES = {
    "r13_p0": "20261213_construct_r13_p0_replan_n37_r01",
    "r13": "20261212_construct_transfer_real_n37_r13",
}
MODEL = "ds/deepseek-flash"


def stage_usage(name, paths):
    counts = Counter()
    seconds = []
    efforts = set()
    for path in paths:
        req = read_json(path)
        if req["model"] != MODEL:
            raise ValueError(f"{path}: unexpected request model")
        efforts.add(req.get("reasoning_effort", "unspecified"))
        counts["requests"] += 1
        counts["reused"] += any(folder.is_symlink() for folder in path.parents)
        prefix = path.name.removesuffix("request.json")
        http = path.with_name(prefix + "http.json")
        reply = path.with_name(prefix + "response.json")
        recorded = http.exists()
        if recorded:
            receipt = read_json(http)
            seconds.append(receipt["seconds"])
            counts["http_errors"] += receipt["status"] >= 400
        if not reply.exists():
            continue
        result = read_json(reply)
        if result["model"] != MODEL or not recorded:
            raise ValueError(f"{reply}: wrong model or missing HTTP record")
        usage = result["usage"]
        counts["responses"] += 1
        counts.update({key: usage[key] for key in TOKENS})
        counts["cached_tokens"] += usage["prompt_tokens_details"]["cached_tokens"]
        if "completion_tokens_details" in usage:
            counts["reasoning_tokens"] += usage["completion_tokens_details"][
                "reasoning_tokens"
            ]
        else:
            counts["missing_reasoning_details"] += 1

    return {
        "stage": name,
        "effort": ",".join(sorted(efforts)),
        **{key: counts[key] for key in BILLED},
        "reused_requests": counts["reused"],
        "cached_tokens": counts["cached_tokens"],
        "reported_reasoning_tokens": counts["reasoning_tokens"]
        if counts["responses"] > counts["missing_reasoning_details"]
        else None,
        "missing_reasoning_details": counts["missing_reasoning_details"],
        "missing_http": counts["requests"] - len(seconds),
        "http_errors": counts["http_errors"],
        "sum_http_s": round(sum(seconds), 3),
        "median_http_s": median(seconds) if seconds else None,
        "max_http_s": max(seconds, default=None),
    }


def compare(run, wall, cases):
    base = ROOT / run
    workers = {}
    for part in ("plan", "gen"):
        meta = read_json(base / part / "plan.json")
        if set(meta["cases"]) != cases:
            raise ValueError(f"{run}: reference cohort differs")
        workers[part] = meta["workers"]
    elapsed = {
        part: read_json(base / part / "summary.json")["elapsed"]
        for part in ("plan", "gen")
    }
    total = sum(elapsed.values())
    return {
        "run": run,
        "workers": workers,
        "elapsed_s": elapsed,
        "total_s": total,
        "target_s": total / 2,
        "reduction_pct": round(100 * (1 - wall / total), 3),
        "at_most_half": wall <= total / 2,
    }


def measure(run):
    names = ("start", "planned", "generation_start", "freeze")
    dates = {key: (run / f"{key}.txt").read_text().strip() for key in names}
    start, planned, generate, freeze = map(datetime.fromisoformat, dates.values())
    if not start <= planned <= generate <= freeze:
        raise ValueError(f"{run}: stage timestamps out of order")
    wall = (freeze - start).total_seconds()
    source = (run / "plan").resolve().parent
    reused = (run / "plan").is_symlink()
    inherited = 0.0
    if reused:
        prior = read_json(source / "timing/summary.json")
        inherited = prior["wall_parts_s"]["plan"]
    plan = read_json(run / "plan/plan.json")
    gen = read_json(run / "gen/plan.json")
    planning = read_json(run / "plan/summary.json")
    generation = read_json(run / "gen/summary.json")
    budget = read_json(run / "cost/budget.json")
    workers = {"plan": plan["workers"], "gen": gen["workers"]}
    if workers != {"plan": 20, "gen": 24}:
        raise ValueError(f"{run}: unexpected concurrency {workers}")
    if not plan["model"] == gen["model"] == budget["model"] == MODEL:
        raise ValueError(f"{run}: unexpected model")
    slots = generation["cases"]
    if not (
        set(plan["cases"]) == set(gen["cases"]) == slots.keys()
        and len(slots) == budget["submissions"] == 37
    ):
        raise ValueError(f"{run}: expected the same 37 submissions")
    attempts = {}
    for sid, rows in sorted(slots.items()):
        # Rejected plans and provider failures have no native execution.
        counts = [
            row["probe_runs"]
            for row in rows
            if "plan_error" not in row and "error" not in row
        ]
        if len(rows) > 10 or any(count > 1 for count in counts):
            raise ValueError(f"{sid}: slot budget exceeded")
        attempts[sid] = sum(counts)
    if (
        sum(attempts.values()) != budget["native_attempts"]
        or max(attempts.values()) != budget["max_attempts_per_case"]
    ):
        raise ValueError(f"{run}: native attempts disagree with the slot audit")

    stages = [
        stage_usage(stage, run.glob(f"plan/cases/*/{stage}/request.json"))
        for stage in plan["stages"]
    ]
    pattern = "gen/cases/*/agentic_construct/exec/*/agent/turn_*_request.json"
    stages.append(stage_usage("generation", run.glob(pattern)))
    for key, rows in (
        ("static_usage", stages[:-1]),
        ("generation_usage", stages[-1:]),
        ("usage", stages),
    ):
        if budget[key] != {k: sum(row[k] for row in rows) for k in BILLED}:
            raise ValueError(f"{run}: {key} disagrees with receipts")
    result = {
        "run": run.name,
        "model": MODEL,
        "workers": workers,
        "timestamps": dates,
        "wall_s": wall,
        "wall_parts_s": {
            "plan": (planned - start).total_seconds(),
            "handoff": (generate - planned).total_seconds(),
            "gen": (freeze - generate).total_seconds(),
        },
        "elapsed_s": {"plan": planning["elapsed"], "gen": generation["elapsed"]},
        "baselines": {
            key: compare(name, wall, slots.keys()) for key, name in BASELINES.items()
        },
        "attempts_by_case": attempts,
        "native_attempts": sum(attempts.values()),
        "max_attempts_per_case": max(attempts.values()),
        "slot_counts": budget["slot_counts"],
        "plan_failures": planning["failures"],
        "generation_errors": generation["errors"],
        "usage": budget["usage"],
        "usage_complete": budget["usage_complete"],
        "reused_requests": sum(row["reused_requests"] for row in stages),
        "stages": stages,
    }
    if reused:
        result["frozen_plan"] = source.name
        result["inherited_plan_s"] = inherited
        result["total_including_plan_s"] = inherited + wall
        del result["baselines"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    summary = measure(args.run)
    args.out.mkdir(parents=True)
    write_json(args.out / "summary.json", summary)
    rows = summary["stages"]
    with (args.out / "stages.tsv").open("w", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=rows[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    print(f"{summary['run']}: {summary['wall_s']:.3f}s", summary.get("baselines", {}))


if __name__ == "__main__":
    main()
