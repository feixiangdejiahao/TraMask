"""Audit one cross-condition arm after replay, independent of manual grading."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from eviweave import cross_context
from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.probe import reported_row_phases
from experiments.behavioral_masking.construct_budget_20261212.score import (
    TOKENS,
    audit_slots,
)
from experiments.behavioral_masking.construct_default_20261213.timing import (
    concurrency,
    requests,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_projection_20261212.score import (
    CASES,
    MODEL,
    collect,
)
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import prompt, sent
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs


def named(event):
    """Compare unique input labels with actual reported observations or operation/read errors."""
    phases = reported_row_phases(event)
    signals, seen = {}, set()
    if not phases:
        return signals
    for row, phase in zip(event["value"]["rows"], phases, strict=True):
        if not isinstance(row, dict) or "input" not in row:
            continue
        label = json.dumps(row["input"], sort_keys=True, ensure_ascii=False)
        if label in seen:
            signals.pop(label, None)
        elif phase in {"observed", "operation", "read"}:
            signals[label] = [phase, row["value" if phase == "observed" else "error"]]
        seen.add(label)
    return signals


def observations(probe, row):
    # Neither raw nor row-level differences identify a benchmark mechanism.
    initial = named(probe["delivered_graft_ev"])
    delivered = named(row["delivered_graft_ev"]) if row["delivered_valid"] else {}
    reference = named(row["reference_graft_ev"]) if row["ref_valid"] else {}
    common = initial.keys() & delivered.keys() & reference.keys()
    stable = {k for k in common if typed_equal(initial[k], delivered[k])}
    return {
        "valid_D": int(row["delivered_valid"]),
        "valid_both": int(row["obs_diff_deliv_vs_ref"] is not None),
        "raw_difference": int(row["obs_diff_deliv_vs_ref"] is True),
        "D0_D_identical": int(row["reproduced_delivered"] is True),
        "D0_two_outcomes": int(len(initial) >= 2),
        "two_common_outcomes": int(len(common) >= 2),
        "stable_raw_difference": int(
            any(not typed_equal(delivered[k], reference[k]) for k in stable)
        ),
    }


def cases(run, plan, times, graded, calls):
    program = (run / "gen/program.txt").read_text()
    tasks, _, _, _ = load_blind_case_inputs(CASES, need_submitted_patch=False)
    cleanup = times["elapsed"] - max(t["frozen"] for t in times["cases"].values())
    for sid in CASES:
        src = run / "plan/cases" / sid
        dst = run / "gen/cases" / sid
        design = src / "design"
        if calls["plan"][sid] != 1 or not (design / "request.json").exists():
            raise ValueError(f"{sid}: expected one design request")
        evidence = read_json(src / "evidence.json")
        if (
            plan["method"] != evidence["cross"]
            or plan["method"] == "cross_a"
            and evidence["relations"]
            or plan["method"] != "cross_c"
            and (evidence["check_blocks"] or evidence["processes"])
        ):
            raise ValueError(f"{sid}: unexpected evidence for {plan['method']}")
        system, user = read_json(design / "request.json")["messages"]
        instruction, message = cross_context.design_input(tasks[sid]["issue"], evidence)
        if system["content"] != instruction or user["content"] != redact(message):
            raise ValueError(f"{sid}: planner did not receive recorded inputs")
        response = design / "response.json"
        usage = Counter()
        if response.exists():
            reply = read_json(response)
            if reply["model"] != MODEL:
                raise ValueError(f"{sid}: unexpected planning response model")
            usage.update({k: reply["usage"][k] for k in TOKENS})
        selection = read_json(src / "selection.json")
        if sid in plan["failures"]:
            if any("invalid" not in item for item in selection):
                raise ValueError(f"{sid}: failed plan has writer assignments")
        elif selection != cross_context.experiments(
            read_json(design / "parsed.json"), evidence
        ):
            raise ValueError(f"{sid}: selection differs from original plan")
        if selection != read_json(dst / "agentic_construct/selection.json"):
            raise ValueError(f"{sid}: selection changed after planning")
        probes = read_json(dst / "frozen.json")["probes"]
        slots = audit_slots(dst, allow_fewer=True)
        counts = Counter()
        for item, slot in zip(selection, slots, strict=True):
            rank = item["rank"]
            writer = "invalid" not in item
            actual = slot["responses"] + int(slot["status"] == "request_error")
            if writer != bool(actual):
                raise ValueError(f"{sid}/{rank}: assignment differs from writer calls")
            if writer:
                system, user = prompt(run, sid, rank)
                _, uses, history, _ = cross_context.writer_context(item, evidence)
                if system["content"] != program or any(
                    sent(txt) not in user["content"]
                    for txt in (
                        uses,
                        history,
                        item["contrast"],
                        item["change"],
                        item["read"],
                    )
                    if txt
                ):
                    raise ValueError(
                        f"{sid}/{rank}: missing planned edit in writer request"
                    )
            cited = (
                [i for i in item["pair_ranks"] if str(i) in evidence["relations"]]
                if writer
                else []
            )
            slot.update(
                writer=int(writer),
                linked_pairs=" ".join(map(str, cited)),
                anchor=item["anchor"] if writer else "",
                pairs=" ".join(map(str, item["pair_ranks"])) if writer else "",
                checks=" ".join(map(str, item["checks"])) if writer else "",
                invalid=item.get("invalid", ""),
                evidence_id="",
                reference_status="",
            )
            counts.update(
                writers=int(writer),
                with_link=int(bool(cited)),
                multi_pair=int(writer and len(set(item["pair_ranks"])) > 1),
                with_check=int(writer and bool(item["checks"])),
                attempts=slot["attempts"],
                gen_requests=actual,
                gen_responses=slot["responses"],
            )
            if slot["construct_rank"]:
                i = slot["construct_rank"] - 1
                event = graded[sid][i]
                slot["evidence_id"] = event["evidence_id"]
                slot["reference_status"] = event["ref_status"]
                metrics = observations(probes[i], event)
                slot.update(metrics)
                counts.update(metrics)
        if counts["gen_requests"] != calls["gen"][sid]:
            raise ValueError(f"{sid}: recorded writer request count mismatch")
        timespan = times["cases"][sid]
        start, planned, frozen = (timespan[k] for k in ("start", "planned", "frozen"))
        if not times["setup"] <= start <= planned <= frozen <= times["elapsed"]:
            raise ValueError(f"{sid}: invalid timing window")
        yield (
            slots,
            {
                "case": sid,
                "plan_failure": plan["failures"].get(sid, ""),
                "plan_requests": 1,
                "pairs": len(evidence["pairs"]),
                "linked_pairs": len(evidence["relations"]),
                "plan_responses": int(response.exists()),
                **{"plan_" + k: usage[k] for k in TOKENS},
                **{"gen_" + k: sum(s[k] for s in slots) for k in TOKENS},
                "slots": len(slots),
                "admitted": len(probes),
                **dict(counts),
                "plan_s": planned - start,
                "gen_s": frozen - planned,
                "case_s": frozen - start,
                "with_shared_s": frozen - start + times["setup"] + cleanup,
            },
        )


def verify(run, out):
    plan = read_json(run / "plan/plan.json")
    if plan["cases"] != CASES or plan["stages"] != ["design"] or "reused_from" in plan:
        raise ValueError(
            "Expected an independent single-stage plan for the 37 submissions"
        )
    times = read_json(run / "gen/timing.json")
    calls = {side: requests(run / side) for side in ("plan", "gen")}
    graded = collect(run / "gen", [run / "eval"])
    slots, rows = [], []
    for batch, row in cases(run, plan, times, graded, calls):
        slots.extend(batch)
        rows.append(row)
    # Keep rejected and invalid slots visible even when there is no replay.
    for data in (slots, rows):
        fields = dict.fromkeys(k for record in data for k in record)
        for i, record in enumerate(data):
            data[i] = {**dict.fromkeys(fields, "" if data is slots else 0), **record}
    totals = {
        k: sum(row[k] for row in rows)
        for k in rows[0]
        if k not in {"case", "plan_failure"} and not k.endswith("_s")
    }
    peak = concurrency(
        times["windows"],
        {
            "plan": totals["plan_requests"],
            "gen": totals["gen_requests"],
            "docker": totals["attempts"],
        },
        times["elapsed"],
        {k: plan["limits"][k] for k in ("plan", "llm", "docker")},
    )
    summary = {
        "run": run.name,
        "method": plan["method"],
        "submissions": len(rows),
        "model": MODEL,
        "default_effort": True,
        "max_slots_per_case": max(r["slots"] for r in rows),
        "max_attempts_per_case": max(r["attempts"] for r in rows),
        "plan_failures": plan["failures"],
        "slot_status": Counter(s["status"] for s in slots),
        "peak": peak,
        "wall_s": times["elapsed"],
        **{
            "mean_" + k: mean(r[k] for r in rows)
            for k in ("plan_s", "gen_s", "case_s", "with_shared_s")
        },
        "tokens": totals["plan_total_tokens"] + totals["gen_total_tokens"],
        "requests_without_usage": sum(
            totals[k + "_requests"] - totals[k + "_responses"] for k in ("plan", "gen")
        ),
        **totals,
    }
    out.mkdir(parents=True)
    table(out / "slots.tsv", slots)
    table(out / "cases.tsv", rows)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    verify(args.run, args.out)
