"""Audit native execution slots, then link manual judgments to frozen replays."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import (
    reviews as review_table,
)
from experiments.behavioral_masking.construct_projection_20261212 import (
    score as projection,
)
from research.v6_host_graft_20261206.case_inputs import ROOT

SLOTS = 10
TOKENS = ("prompt_tokens", "completion_tokens", "total_tokens")


def audit_slots(case_dir, *, allow_fewer=False, model=projection.MODEL):
    sid = case_dir.name
    root = case_dir / "agentic_construct"
    selection = read_json(root / "selection.json")
    size = len(selection) if allow_fewer else SLOTS
    ranks = range(1, size + 1)
    if not 1 <= size <= SLOTS or [item["rank"] for item in selection] != list(ranks):
        raise ValueError(f"{sid}: expected {size} ordered selections within budget")
    folders = [root / "exec" / f"slot_{i:02d}" for i in ranks]
    if set((root / "exec").iterdir()) != set(folders):
        raise ValueError(f"{sid}: execution slots differ from selection")

    frozen = {}
    for rank, probe in enumerate(read_json(case_dir / "frozen.json")["probes"], 1):
        i = probe["slot_rank"]
        if type(i) is not int or i not in ranks or i in frozen:
            raise ValueError(f"{sid}: invalid or repeated frozen slot {i}")
        if probe["construct_rank"] != rank:
            raise ValueError(f"{sid}: inconsistent frozen rank {rank}")
        frozen[i] = probe

    rows = []
    for i, folder in enumerate(folders, 1):
        usage = Counter()
        for path in (folder / "agent").glob("turn_*_response.json"):
            response = read_json(path)
            if response["model"] != model:
                raise ValueError(f"unexpected model in {path}")
            usage["responses"] += 1
            usage.update({k: response["usage"][k] for k in TOKENS})

        record = folder / "error.json"
        if record.exists():
            attempts = []
            status = "request_error"
        else:
            record = folder / "discovered_context.json"
            context = read_json(record)
            if usage["responses"] != context["turns"]:
                raise ValueError(f"{folder}: missing or extra model responses")
            attempts = context["probe_attempts"]
            status = "no_probe"

        # Count submitted programs, including attempts rejected after execution.
        scripts = list(folder.rglob("probe_run.txt"))
        if len(scripts) > 1 or len(attempts) > 1:
            raise ValueError(f"{folder}: multiple native attempts")
        if scripts != [
            folder / "exec" / a["exec_dir"] / "probe_run.txt" for a in attempts
        ]:
            raise ValueError(f"{folder}: scripts disagree with probe attempts")
        probe = frozen.get(i)
        attempt = attempts[0] if attempts else None
        if attempt:
            status = (
                "admitted" if attempt["align_status"].startswith("ok") else "rejected"
            )
        if (status == "admitted") != (probe is not None):
            raise ValueError(
                f"{folder}: slot admission disagrees with frozen portfolio"
            )
        if probe and (
            probe["candidate_id"] != attempt["candidate_id"]
            or root / "exec" / probe["exec_dir"] != scripts[0].parent
        ):
            raise ValueError(f"{folder}: frozen probe belongs to a different attempt")
        rows.append(
            {
                "case": sid,
                "slot_rank": i,
                "status": status,
                "attempts": len(scripts),
                "align_status": attempt["align_status"] if attempt else "",
                "candidate_id": attempt["candidate_id"] if attempt else "",
                "construct_rank": probe["construct_rank"] if probe else "",
                "responses": usage["responses"],
                **{k: usage[k] for k in TOKENS},
                "record": str(record),
            }
        )
    return rows


def score(run, evaluation, out, reviews):
    plan = read_json(run / "plan.json")
    cases = projection.CASES
    if sorted(plan["cases"]) != cases:
        raise ValueError("unexpected generation case list")
    slots = []
    for sid in cases:
        case = run / "cases" / sid
        selected = ROOT / plan["ranked"] / "cases" / sid / "selection.json"
        if read_json(selected) != read_json(case / "agentic_construct/selection.json"):
            raise ValueError(f"{sid}: slots differ from the pre-execution ranking")
        slots.extend(
            audit_slots(
                case, allow_fewer=bool(plan.get("transfer")), model=plan["model"]
            )
        )
    graded = projection.collect(run, [evaluation])
    rank_to_slot = {
        (s["case"], s["construct_rank"]): s["slot_rank"]
        for s in slots
        if s["construct_rank"]
    }
    evidence = review_table.link(reviews, run, graded, rank_to_slot)
    hits = [row["case"] for row in evidence if row["status"] == "hit"]
    direct = [row["case"] for row in evidence if row["judgment"] == "direct"]
    text_only = [row["case"] for row in evidence if row["judgment"] == "text_only"]

    attempts = Counter()
    for slot in slots:
        attempts[slot["case"]] += slot["attempts"]
    events = [event for rows in graded.values() for event in rows]
    counts = Counter(s["status"] for s in slots)
    usage = {k: sum(s[k] for s in slots) for k in ("responses", *TOKENS)}
    usage["requests"] = usage["responses"] + counts["request_error"]
    summary = {
        "model": plan["model"],
        "run": str(run),
        "evaluation": str(evaluation),
        "ranking": plan["ranked"],
        "submissions": len(cases),
        "hit_count": len(hits),
        "hits": hits,
        "direct_count": len(direct),
        "direct_hits": direct,
        "text_only_count": len(text_only),
        "text_only": text_only,
        "reference_comparisons": Counter(
            r["comparison"] for r in evidence if r["status"] == "hit"
        ),
        "outstanding": [s for s in cases if s not in hits],
        "unknown": [r["case"] for r in evidence if r["status"] == "unknown"],
        "slots_per_case": Counter(s["case"] for s in slots)
        if plan.get("transfer")
        else SLOTS,
        "slot_counts": counts,
        "setup_error_count": sum(s["align_status"] == "setup_error" for s in slots),
        "native_attempts": sum(attempts.values()),
        "attempts_by_case": attempts,
        "max_attempts_per_case": max(attempts.values()),
        "probes": len(events),
        "valid_D": sum(e["delivered_valid"] for e in events),
        "valid_both": sum(e["obs_diff_deliv_vs_ref"] is not None for e in events),
        "raw_differences": sum(e["obs_diff_deliv_vs_ref"] is True for e in events),
        "usage": usage,
    }
    out.mkdir(parents=True)
    for filename, rows in (("evidence.tsv", evidence), ("slots.tsv", slots)):
        with (out / filename).open("w") as f:
            writer = csv.DictWriter(
                f, fieldnames=rows[0], delimiter="\t", lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
    write_json(out / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument(
        "evaluation", type=Path, help="Output of construct_projection_20261212.evaluate"
    )
    parser.add_argument("out", type=Path)
    parser.add_argument("--reviews", nargs="+", required=True, type=Path)
    args = parser.parse_args()
    result = score(args.run, args.evaluation, args.out, args.reviews)
    print(
        f"{result['direct_count']}/{result['submissions']} direct hits, {result['text_only_count']} text-only, "
        f"{result['probes']} admitted, {result['native_attempts']} native attempts"
    )


if __name__ == "__main__":
    main()
