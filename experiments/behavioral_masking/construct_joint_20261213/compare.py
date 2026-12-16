"""Summarize completed arms, failed planning pilots and unexecuted calibration."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_joint_20261213.timing import MODEL, ROOT
from experiments.behavioral_masking.construct_transfer_20261212.score import (
    MINIMUM_HITS,
)


def usage(paths):
    total = Counter()
    for path in paths:
        info = read_json(path)
        if info["model"] != MODEL:
            raise ValueError(f"{path}: wrong billing model")
        total["tokens"] += info["usage"]["total_tokens"]
        total["responses"] += 1
    return total


def native(root):
    for path in root.glob(
        "gen/cases/*/agentic_construct/exec/*/exec/*/native_delivered/result.json"
    ):
        info = read_json(path)
        run = info["execution"]
        yield {
            "run": root.name,
            "case": path.parents[6].name,
            "slot": int(path.parents[3].name.split("_")[1]),
            "status": info["status"],
            "elapsed_s": run["elapsed_seconds"] if run else "",
            "timed_out": run["timed_out"] if run else "",
            "timeout_s": run["timeout_seconds"] if run else "",
        }


def corrections(root):
    """Link the pre-execution diagnostic to the *same* slot's eventual outcome."""
    with (root / "score/slots.tsv").open() as file:
        for row in csv.DictReader(file, delimiter="\t"):
            message = Path(row["record"]).parent / "agent/turn_02_request.json"
            if not message.exists():
                continue
            note = read_json(message)["messages"][-1]["content"].splitlines()[0]
            yield {
                "run": root.name,
                "case": row["case"],
                "slot": row["slot_rank"],
                "reason": note,
                "named_export": int("has no named export" in note),
                "syntax": int("syntax_error" in note),
                "attempts": row["attempts"],
                "status": row["status"],
                "request": str(message),
            }


def summaries(root, cases):
    timing = read_json(root / "timing/summary.json")
    budget = read_json(root / "score/budget.json")
    scores = read_json(root / "score/summary.json")
    (row_audit,) = read_json(root / "rows/summary.json").values()
    (imports,) = read_json(root / "imports/summary.json").values()
    with (root / "score/evidence.tsv").open() as f:
        evidence = list(csv.DictReader(f, delimiter="\t"))
    with (root / "audit/slots.tsv").open() as f:
        slots = {(r["case"], r["slot"]): r for r in csv.DictReader(f, delimiter="\t")}
    if len(evidence) != 37 or {r["case"] for r in evidence} != set(cases):
        raise ValueError(f"{root}: missing case or duplicate")
    direct = [r for r in evidence if r["judgment"] == "direct"]
    if {r["case"] for r in direct} != set(scores["direct_hits"]):
        raise ValueError(f"{root}: inconsistent direct hits")
    links = [slots[r["case"], r["slot_rank"]] for r in direct]
    for r in evidence:
        cases[r["case"]][root.name.split("_")[-1]] = r["judgment"]
    return {
        "run": root.name,
        "direct": len(direct),
        "direct_ref": sum(r["comparison"] == "contrast" for r in direct),
        "text_only": scores["text_only_count"],
        "unknown": sum(r["judgment"] == "unknown" for r in evidence),
        "direct_cited_pair": sum(int(r["cited_pair"]) for r in links),
        "direct_cited_step": sum(int(r["cited_step"]) for r in links),
        "direct_no_citation": sum(
            r["cited_step"] == r["cited_pair"] == "0" for r in links
        ),
        "no_citation": sum(
            r["cited_step"] == r["cited_pair"] == "0" for r in slots.values()
        ),
        "planned": len(slots),
        "native": timing["native_attempts"],
        "admitted": scores["probes"],
        "observed_rows": row_audit["D0"]["rows"]["observed"],
        "import_errors": imports["diagnostics"],
        "two_outcomes": sum(int(r["two_reported_outcomes"]) for r in slots.values()),
        "raw_differences": scores["raw_differences"],
        "plan_s": timing["wall_parts_s"]["plan"],
        "generation_s": timing["wall_parts_s"]["gen"],
        "wall_s": timing["wall_s"],
        "frozen_plan": timing.get("frozen_plan", ""),
        "total_with_plan_s": timing.get("total_including_plan_s", timing["wall_s"]),
        "max_attempts": timing["max_attempts_per_case"],
        "tokens": timing["usage"]["total_tokens"],
        "complete_usage": budget["usage_complete"],
        "within_600s": timing.get("total_including_plan_s", timing["wall_s"]) <= 600,
        "meets": "frozen_plan" not in timing
        and len(direct) >= MINIMUM_HITS
        and timing["wall_s"] <= 600
        and budget["within_slots"],
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("out", type=Path)
    ap.add_argument("runs", type=Path, nargs="+")
    args = ap.parse_args()
    cases = {
        sid: {"case": sid}
        for sid in read_json(args.runs[0] / "plan/plan.json")["cases"]
    }
    baselines = {
        "historical_r13": ROOT / "20261213_score_recheck_r01/r13/real",
        "r13_p0": ROOT / "20261213_construct_r13_p0_replan_n37_r01",
    }
    for key, base in baselines.items():
        with (base / "score/evidence.tsv").open() as file:
            labels = {
                r["case"]: r["judgment"] for r in csv.DictReader(file, delimiter="\t")
            }
        if labels.keys() != cases.keys():
            raise ValueError(f"{base}: baseline cohort differs")
        for sid, label in labels.items():
            cases[sid][key] = label
    results = [summaries(root, cases) for root in args.runs]
    for result in results:
        version = result["run"].split("_")[-1]
        for key in baselines:
            hit = {sid for sid, row in cases.items() if row[version] == "direct"}
            previous = {sid for sid, row in cases.items() if row[key] == "direct"}
            result[key + "_retained"] = len(hit & previous)
            result[key + "_lost"] = ",".join(sorted(previous - hit))
            result[key + "_gained"] = ",".join(sorted(hit - previous))
    ledger = []
    pilots = [
        *ROOT.glob("20261213_construct_joint_r[0-9][0-9]"),
        *ROOT.glob("20261213_construct_joint_calibration_r*"),
    ]
    for root in sorted(pilots):
        requests = list(root.rglob("*request.json"))
        billed = usage(root.rglob("*response.json"))
        ledger.append(
            {
                "run": root.name,
                "requests": len(requests),
                "responses": billed["responses"],
                "tokens": billed["tokens"],
                "scored": (root / "score/summary.json").exists(),
            }
        )
    history = [
        ROOT / name
        for name in (
            "20261212_construct_transfer_real_n37_r13",
            "20261213_construct_r13_p0_fixed_n37_r01",
            "20261213_construct_r13_p0_replan_n37_r01",
        )
    ]
    executions = []
    for root in history + args.runs:
        rows = list(native(root))
        if len(rows) != read_json(root / "score/budget.json")["native_attempts"]:
            raise ValueError(f"{root}: native attempts disagree")
        executions.extend(rows)
    args.out.mkdir(parents=True)
    for arm in results:
        arm["timed_out"] = sum(
            row["timed_out"] is True for row in executions if row["run"] == arm["run"]
        )
    table(args.out / "arms.tsv", results)
    table(args.out / "cases.tsv", list(cases.values()))
    table(
        args.out / "native.tsv",
        sorted(executions, key=lambda r: (r["run"], r["case"], r["slot"])),
    )
    table(args.out / "ledger.tsv", ledger)
    table(
        args.out / "corrections.tsv",
        [r for root in args.runs for r in corrections(root)],
    )
    write_json(
        args.out / "summary.json",
        {
            "arms": results,
            "exploration_known_tokens": sum(r["tokens"] for r in ledger),
        },
    )


if __name__ == "__main__":
    main()
