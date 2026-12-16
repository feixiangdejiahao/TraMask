"""Sum transfer receipts, including abandoned plans, in the supplied run order.

Each usage.tsv row charges one stage. Cached and reasoning tokens are subsets
of prompt and completion tokens. Tool calls are normal non-stop responses.
"""

import argparse
import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

TOKENS = ("prompt_tokens", "completion_tokens", "total_tokens")
BILLED = ("requests", "responses", *TOKENS)
FIELDS = (
    *BILLED,
    "cached_tokens",
    "reasoning_tokens",
    "no_response",
    "non_stop",
    "tool_calls",
    "length",
)


def read(path):
    return json.loads(path.read_bytes())


def charge(request, model, counts, missing, unusual):
    if read(request)["model"] != model:
        raise ValueError(f"unexpected model in {request}")
    counts["requests"] += 1
    path = request.with_name(
        request.name.removesuffix("request.json") + "response.json"
    )
    if not path.is_file():
        counts["no_response"] += 1
        missing.append(str(request))
        return
    response = read(path)
    usage = response["usage"]
    if response["model"] != model:
        raise ValueError(f"unexpected model in {path}")
    if usage["prompt_tokens"] + usage["completion_tokens"] != usage["total_tokens"]:
        raise ValueError(f"inconsistent token counts in {path}")
    counts["responses"] += 1
    counts.update({k: usage[k] for k in TOKENS})
    counts["cached_tokens"] += usage["prompt_tokens_details"]["cached_tokens"]
    counts["reasoning_tokens"] += usage["completion_tokens_details"]["reasoning_tokens"]
    reason = response["choices"][0]["finish_reason"]
    counts["non_stop"] += reason != "stop"
    counts["tool_calls"] += reason == "tool_calls"
    counts["length"] += reason == "length"
    if reason not in ("stop", "tool_calls"):
        unusual[str(path)] = reason


def totals(rows):
    return {key: sum(row[key] for row in rows) for key in FIELDS}


def collect(root):
    plan = read(root / "plan/plan.json")
    stages = {stage: Counter(dict.fromkeys(FIELDS, 0)) for stage in plan["stages"]}
    missing, unusual = [], {}
    # R01 questions/ and frozen/ contain copies of the original receipts.
    for path in sorted(root.glob("plan/cases/*/*/request.json")):
        charge(path, plan["model"], stages[path.parent.name], missing, unusual)
    static = totals(stages.values())
    generation = Counter(dict.fromkeys(FIELDS, 0))
    pattern = "gen/cases/*/agentic_construct/exec/*/agent/turn_*_request.json"
    for path in sorted(root.glob(pattern)):
        charge(path, plan["model"], generation, missing, unusual)
    stages["generation"] = generation
    usage = totals(stages.values())

    checked = []
    for name in ("cost", "score"):
        path = root / name / "budget.json"
        if path.is_file():
            budget = read(path)
            for key, counts in (
                ("static_usage", static),
                ("generation_usage", generation),
                ("usage", usage),
            ):
                if budget[key] != {k: counts[k] for k in BILLED}:
                    raise ValueError(f"{path}: {key} disagrees with raw receipts")
            checked.append(name)

    replayed = (root / "eval/summary.json").is_file()
    if "score" in checked:
        status = "scored"
    elif "cost" in checked or replayed or (root / "gen/summary.json").is_file():
        status = "executed"
    elif generation["requests"]:
        status = "generation_incomplete"
    else:
        status = "plan_only"
    return {
        "run": root.name,
        "version": plan["method"] if "method" in plan else root.name.rsplit("_", 1)[1],
        "arm": plan["arm"],
        "model": plan["model"],
        "status": status,
        "cases": len(plan["cases"]),
        "selections": sum(
            (root / "plan/cases" / sid / "selection.json").is_file()
            for sid in plan["cases"]
        ),
        "plan_complete": (root / "plan/summary.json").is_file(),
        "replay_complete": replayed,
        "checked_budgets": checked,
        "unanswered_requests": missing,
        "other_finish_reasons": unusual,
        "stages": stages,
        "usage": usage,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    roots = dict.fromkeys(path.resolve() for path in args.runs)
    runs = [collect(root) for root in roots]
    # Each arm owes its full planning cost. Replaying a single frozen plan
    # with a new writer does not send those planning requests a second time.
    first = {}
    for root, run in zip(roots, runs, strict=True):
        sources = {}
        for stage in run["stages"]:
            if stage == "generation":
                sources[stage] = run["run"]
                continue
            keys = tuple(
                sorted(
                    p.resolve() for p in root.glob(f"plan/cases/*/{stage}/request.json")
                )
            )
            sources[stage] = first.setdefault(keys, run["run"]) if keys else run["run"]
        run["stage_source"] = sources
        run["incremental"] = totals(
            [
                row
                for stage, row in run["stages"].items()
                if sources[stage] == run["run"]
            ]
        )
    summary = {
        "runs": runs,
        "total": totals([r["incremental"] for r in runs]),
        "sum_of_arm_costs": totals([r["usage"] for r in runs]),
    }
    for key in ("arm", "version"):
        groups = defaultdict(list)
        for run in runs:
            groups[run[key]].append(run["usage"])
        summary["by_" + key] = {group: totals(rows) for group, rows in groups.items()}

    args.out.mkdir(parents=True)
    columns = (
        "run",
        "version",
        "arm",
        "status",
        "cases",
        "selections",
        "plan_complete",
        "replay_complete",
    )
    with (args.out / "usage.tsv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(
            (
                *columns,
                "stage",
                "stage_source",
                *FIELDS,
                "run_cumulative_tokens",
                "cumulative_tokens",
            )
        )
        cumulative = 0
        for run in runs:
            subtotal = 0
            for stage, row in run["stages"].items():
                subtotal += row["total_tokens"]
                if run["stage_source"][stage] == run["run"]:
                    cumulative += row["total_tokens"]
                writer.writerow(
                    (
                        *(run[k] for k in columns),
                        stage,
                        run["stage_source"][stage],
                        *(row[k] for k in FIELDS),
                        subtotal,
                        cumulative,
                    )
                )
    (args.out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary["total"]))


if __name__ == "__main__":
    main()
