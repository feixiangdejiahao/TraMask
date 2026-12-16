"""Pair the same ranked questions across executions and compare review evidence."""

import argparse
import csv
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM, ROOT

BASELINE = RESULTS_BM / "20261212_construct_prepared_score_n37_r01"


def evidence(directory):
    with (directory / "evidence.tsv").open() as f:
        return {row["case"]: row for row in csv.DictReader(f, delimiter="\t")}


def by_slot(directory):
    with (directory / "slots.tsv").open() as f:
        return {
            (r["case"], int(r["slot_rank"])): r
            for r in csv.DictReader(f, delimiter="\t")
        }


def generation_cost(slots):
    """Separate repeatedly supplied context from reasoning and program generation."""
    usage = Counter()
    tools = Counter()
    for row in slots.values():
        folder = (ROOT / row["record"]).parent / "agent"
        for path in folder.glob("turn_*_response.json"):
            reply = read_json(path)
            counts = reply["usage"]
            reasoning = counts["completion_tokens_details"]["reasoning_tokens"]
            usage.update(
                prompt_tokens=counts["prompt_tokens"],
                cache_hits=counts["prompt_cache_hit_tokens"],
                reasoning_tokens=reasoning,
                other_completion_tokens=counts["completion_tokens"] - reasoning,
            )
            if path.name != "turn_01_response.json":
                usage.update(
                    later_prompt_tokens=counts["prompt_tokens"],
                    later_total_tokens=counts["total_tokens"],
                )
            message = reply["choices"][0]["message"]
            tools.update(tc["function"]["name"] for tc in message.get("tool_calls", []))
    return {"usage": usage, "requested_tools": tools}


def design_costs(bill):
    per_case = Counter()
    (archive,) = bill["design"]
    with (ROOT / archive["root"] / "calls.tsv").open() as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["status"] == "used":
                sid = row["call"].split("/")[0]
                kind = (
                    "activation" if row["batch"].startswith("activation_") else "other"
                )
                per_case[sid, kind] += int(row["total_tokens"])
    return {
        sid: {
            "v2": per_case[sid, "other"] + per_case[sid, "activation"],
            "lean": per_case[sid, "other"]
            + (per_case[sid, "activation"] if archive["stage"] == "v2" else 0),
        }
        for sid, _ in per_case
    }


def compare(score, out):
    old, new = evidence(BASELINE), evidence(score)
    before, after = by_slot(BASELINE), by_slot(score)
    v2 = read_json(BASELINE / "summary.json")
    summary = read_json(score / "summary.json")
    bill = read_json(score / "budget.json")
    design = design_costs(bill)
    if old.keys() != new.keys() or before.keys() != after.keys():
        raise ValueError("the two runs must cover the same cases and slots")
    matrix = []
    turns, materials, effects = Counter(), Counter(), Counter()
    for sid in sorted(old):
        name = Path("cases") / sid / "agentic_construct/selection.json"
        original = read_json(ROOT / v2["run"] / name)
        current = read_json(ROOT / summary["run"] / name)
        if [r["contrast"] for r in original] != [r["contrast"] for r in current]:
            raise ValueError(f"{sid} has different primary contrasts")
        for item in current:
            index = item["rank"]
            v, u = before[sid, index], after[sid, index]
            folder = (ROOT / u["record"]).parent / "agent"
            turns[u["responses"]] += 1
            effects[f"{v['status']} -> {u['status']}"] += 1
            msg = read_json(folder / "turn_01_request.json")["messages"][1]["content"]
            for label, heading in (
                ("local", "Inline setup normally provided by helpers or hooks."),
                (
                    "base",
                    "EXISTING CALLER FROM BASE (adapt its paths, never import a test)",
                ),
                (
                    "implementation",
                    "RELATED SUBMITTED IMPLEMENTATION EXCERPT (not a specification)",
                ),
            ):
                materials[label] += (heading + "\n--- ") in msg
        sample = {
            "case": sid,
            "before": old[sid]["status"],
            "after": new[sid]["status"],
            "before_reference": old[sid]["comparison"],
            "after_reference": new[sid]["comparison"],
            "before_example": old[sid]["slot_rank"],
            "after_example": new[sid]["slot_rank"],
        }
        for label, slots in (("v2", before), ("lean", after)):
            for field in (
                "responses",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
            ):
                sample[f"{label}_{field}"] = sum(
                    int(slots[sid, item["rank"]][field]) for item in current
                )
            sample[f"{label}_design_tokens"] = design[sid][label]
            sample[f"{label}_full_tokens"] = (
                sample[f"{label}_total_tokens"] + design[sid][label]
            )
        matrix.append(sample)
    hits1, hits2 = set(v2["hits"]), set(summary["hits"])
    reduction = [1 - r["lean_total_tokens"] / r["v2_total_tokens"] for r in matrix]
    full = [1 - r["lean_full_tokens"] / r["v2_full_tokens"] for r in matrix]
    for label, total in (
        ("v2", bill["v2_tokens"]),
        ("lean", bill["usage"]["total_tokens"]),
    ):
        if sum(row[f"{label}_full_tokens"] for row in matrix) != total:
            raise ValueError(f"{label}: per-case costs do not match the ledger")
    overview = {
        "before": str(BASELINE.relative_to(ROOT)),
        "after": str(score),
        "same_primary_questions": len(after),
        "new_hits": sorted(hits2 - hits1),
        "lost_hits": sorted(hits1 - hits2),
        "retained_hits": len(hits1 & hits2),
        "same_representative_slot": sorted(
            sid
            for sid in hits1 & hits2
            if old[sid]["slot_rank"] == new[sid]["slot_rank"]
        ),
        "retrieved_excerpts": materials,
        "responses_per_slot": turns,
        "slot_transitions": effects,
        "end_to_end_recorded": {
            "median_case_fraction_saved": median(full),
            "min_case_fraction_saved": min(full),
            "max_case_fraction_saved": max(full),
            "cases_above_half_saved": sum(x > 0.5 for x in full),
            "cases_with_reduction": sum(x > 0 for x in full),
        },
        "generation_only": {
            "v2": generation_cost(before),
            "lean": generation_cost(after),
            "median_case_fraction_saved": median(reduction),
            "min_case_fraction_saved": min(reduction),
            "max_case_fraction_saved": max(reduction),
            "cases_with_reduction": sum(x > 0 for x in reduction),
            "fraction_saved": 1
            - summary["usage"]["total_tokens"] / v2["usage"]["total_tokens"],
        },
    }
    out.mkdir(parents=True)
    with (out / "cases.tsv").open("w") as f:
        writer = csv.DictWriter(
            f, fieldnames=matrix[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(matrix)
    write_json(out / "summary.json", overview)
    print(overview)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    compare(args.score, args.out)
