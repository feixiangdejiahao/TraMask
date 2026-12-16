"""Audit elapsed time, resource occupancy and default-effort Construct requests.

Each case keeps its waits for model and execution slots after starting work.
Report initial dispatch delay separately. The conservative comparison charges
all common setup and teardown to every case, including cases without probes.
"""

import argparse
import csv
from collections import Counter
from itertools import accumulate
from pathlib import Path
from statistics import mean, quantiles

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212.score import audit_slots
from experiments.behavioral_masking.construct_projection_20261212.score import (
    CASES,
    MODEL,
)
from research.v6_host_graft_20261206.case_inputs import ROOT

LIMITS = {"plan": 20, "llm": 24, "docker": 16}
TARGET = 300


def distribution(values):
    cuts = quantiles(values, n=100, method="inclusive")
    return {
        "mean": mean(values),
        "p50": cuts[49],
        "p90": cuts[89],
        "p95": cuts[94],
        "max": max(values),
    }


def peak(intervals):
    # Semaphore ownership is half-open. At a handoff the release comes first.
    events = [(start, 1) for start, end in intervals if start < end]
    events.extend((end, -1) for start, end in intervals if start < end)
    return max(accumulate(delta for _, delta in sorted(events)), default=0)


def concurrency(windows, expected, elapsed, limits=LIMITS):
    observed = {}
    for name, count in expected.items():
        spans = windows[name]
        if len(spans) != count:
            raise ValueError(f"{name}: {len(spans)} intervals for {count} receipts")
        if any(not 0 <= a <= b <= elapsed for a, b in spans):
            raise ValueError(f"{name}: interval outside the recorded batch")
        observed[name] = peak(spans)
    observed["llm"] = peak(windows["plan"] + windows["gen"])
    for name, limit in limits.items():
        if observed[name] > limit:
            raise ValueError(f"{name}: observed {observed[name]} concurrent calls")
    return observed


def requests(root, model=MODEL):
    """Count actual outbound payloads, including static edits and failed calls."""
    counts = Counter()
    for path in root.rglob("*request.json"):
        body = read_json(path)
        if body["model"] != model or {"reasoning_effort", "thinking"} & body.keys():
            raise ValueError(f"{path}: expected {model} with both effort fields absent")
        sid = path.relative_to(root / "cases").parts[0]
        if sid not in CASES:
            raise ValueError(f"{path}: unexpected submission")
        counts[sid] += 1
    return counts


def reused_cost(source, rows, summary):
    """Charge the original parallel discovery wait without combining two clocks."""
    original = read_json(ROOT / source / "gen/timing.json")
    cases = original["cases"]
    shared = original["setup"] + (
        original["elapsed"] - max(case["frozen"] for case in cases.values())
    )
    for row in rows:
        case = cases[row["case"]]
        if not case["start"] <= case["views_ready"] <= case["planned"]:
            raise ValueError(f"{row['case']}: invalid discovery interval")
        wait = case["views_ready"] - case["start"]
        row["reused_plan_requests"] = row["plan_requests"]
        row["plan_requests"] = 0
        row["reused_views_s"] = wait
        row["estimated_case_s"] = row["case_s"] + wait
        row["estimated_with_shared_s"] = row["with_shared_s"] + wait + shared
    summary.update(
        scope="incremental",
        reused_from=source,
        reused_plan_requests=sum(row["reused_plan_requests"] for row in rows),
        original_shared_s=shared,
        mean_reused_views_s=mean(row["reused_views_s"] for row in rows),
        mean_estimated_case_s=mean(row["estimated_case_s"] for row in rows),
        mean_estimated_with_shared_s=mean(
            row["estimated_with_shared_s"] for row in rows
        ),
        within_target_with_shared=None,
        within_target_including_queue=None,
    )


def measure(run):
    timing = read_json(run / "gen/timing.json")
    cases = timing["cases"]
    if sorted(cases) != CASES:
        raise ValueError(f"{run}: expected timing for the 37 submissions")
    setup, wall = timing["setup"], timing["elapsed"]
    cleanup = wall - max(row["frozen"] for row in cases.values())
    design = read_json(run / "plan/plan.json")
    source = design.get("reused_from")
    model = design["model"]
    plan, gen = requests(run / "plan", model), requests(run / "gen", model)
    rows = []
    for sid in CASES:
        case = cases[sid]
        start, planned, frozen = case["start"], case["planned"], case["frozen"]
        if not 0 <= setup <= start <= planned <= frozen <= wall:
            raise ValueError(f"{sid}: case timestamps out of order")
        slots = audit_slots(run / "gen/cases" / sid, allow_fewer=True, model=model)
        status = Counter(slot["status"] for slot in slots)
        turns = sum(slot["responses"] for slot in slots) + status["request_error"]
        if not plan[sid]:
            evidence = read_json(run / "plan/cases" / sid / "evidence.json")
            if len(evidence.get("changes", {})) != 10:
                raise ValueError(f"{sid}: missing plan without ten fixed comparisons")
        if gen[sid] != turns:
            raise ValueError(
                f"{sid}: missing plan or inconsistent writer request count"
            )
        rows.append(
            {
                "case": sid,
                "start_s": start,
                "planned_s": planned,
                "frozen_s": frozen,
                "queue_s": start - setup,
                "plan_s": planned - start,
                "gen_s": frozen - planned,
                "case_s": frozen - start,
                "with_shared_s": frozen - start + setup + cleanup,
                "including_queue_s": frozen + cleanup,
                "plan_requests": plan[sid],
                "gen_requests": gen[sid],
                "slots": len(slots),
                "attempts": sum(slot["attempts"] for slot in slots),
                "admitted": status["admitted"],
            }
        )

    attempts = sum(row["attempts"] for row in rows)
    calls = {"plan": 0 if source else plan.total(), "gen": gen.total()}
    configured = design.get("limits", LIMITS)
    limits = {k: configured[k] for k in LIMITS}
    observed = concurrency(
        timing["windows"], dict(calls, docker=attempts), wall, limits
    )
    observed["cases"] = peak([(row["start_s"], row["frozen_s"]) for row in rows])
    stats = {
        field: distribution([row[field] for row in rows])
        for field in (
            "queue_s",
            "plan_s",
            "gen_s",
            "case_s",
            "with_shared_s",
            "including_queue_s",
        )
    }
    summary = {
        "run": run.name,
        "submissions": len(rows),
        "wall_s": wall,
        "setup_s": setup,
        "cleanup_s": cleanup,
        "mean_case_s": stats["case_s"]["mean"],
        "mean_with_shared_s": stats["with_shared_s"]["mean"],
        "mean_including_queue_s": stats["including_queue_s"]["mean"],
        "target_s": TARGET,
        "within_target_with_shared": stats["with_shared_s"]["mean"] <= TARGET,
        "within_target_including_queue": stats["including_queue_s"]["mean"] <= TARGET,
        "distribution": stats,
        "peak": observed,
        "limits": limits,
        "model": model,
        "effort_fields_absent": True,
        "requests": calls,
        "native_attempts": attempts,
        "max_attempts_per_case": max(row["attempts"] for row in rows),
        "admitted": sum(row["admitted"] for row in rows),
    }
    if source:
        reused_cost(source, rows, summary)
    return summary, rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    summary, rows = measure(args.run)
    args.out.mkdir(parents=True)
    write_json(args.out / "summary.json", summary)
    with (args.out / "cases.tsv").open("w", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=rows[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    if "reused_from" in summary:
        print(
            f"{summary['run']} incremental wall {summary['wall_s']:.3f}s, "
            f"incremental mean with shared work {summary['mean_with_shared_s']:.3f}s, "
            f"estimated full mean with shared work "
            f"{summary['mean_estimated_with_shared_s']:.3f}s, "
            f"incremental peak {summary['peak']}"
        )
        return
    print(
        f"{summary['run']} wall {summary['wall_s']:.3f}s, "
        f"mean with shared work {summary['mean_with_shared_s']:.3f}s, "
        f"mean including queue {summary['mean_including_queue_s']:.3f}s, "
        f"peak {summary['peak']}"
    )


if __name__ == "__main__":
    main()
