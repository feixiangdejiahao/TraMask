"""Make a separate evaluation copy after a Docker start failure in a one-call suite.

Requires all selections, explicit interrupted slot numbers, and actual D0 results
for every admitted probe. Neither the provider nor Docker is called here.
"""

import argparse
import shutil
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import select_probe_event
from experiments.behavioral_masking.construct_budget_20261212.score import audit_slots
from experiments.behavioral_masking.construct_default_20261213.timing import requests
from research.v6_host_graft_20261206.exp_runtime import read_slot_result


def freeze_case(case, interrupted):
    sid = case.name
    root = case / "agentic_construct"
    probes = []
    for item in read_json(root / "selection.json"):
        rank = item["rank"]
        folder = root / "exec" / f"slot_{rank:02d}"
        record = folder / "discovered_context.json"
        key = f"{sid}/{rank}"
        if key in interrupted:
            (script,) = (folder / "exec").glob("*/probe_run.txt")
            native = script.parent / "native_delivered"
            if (
                record.exists()
                or not (native / "plan.json").is_file()
                or (native / "result.json").exists()
            ):
                raise ValueError(f"{key}: not an interrupted native attempt")
            # An explicit rejection record in the evaluation copy only. Charge one
            # attempt for the written script, with no synthetic native observation.
            attempt = {
                "candidate_id": script.parent.name.removeprefix("01_"),
                "exec_dir": script.parent.name,
                "align_status": "missing_d0_receipt",
            }
            write_json(
                record,
                {
                    "case": sid,
                    "turns": 0,
                    "probe_attempts": [attempt],
                    "interrupted": interrupted[key],
                },
            )
            continue
        context = read_json(record)
        for cid in context["admitted_ids"]:
            spec = context["admitted_specs"][cid]
            directory = folder / "exec" / spec["exec_dir"]
            native = directory / "native_delivered"
            result = read_slot_result(read_json(native / "result.json"))
            event, status, _ = select_probe_event(result)
            if not status.startswith("ok"):
                raise ValueError(f"{key}: no D0 event for admitted probe")
            slot = read_json(native / "plan.json")
            (host,) = slot["files"]
            source = item["probe"]
            probes.append(
                {
                    "case": sid,
                    "candidate_id": cid,
                    "slot_rank": rank,
                    "construct_rank": len(probes) + 1,
                    "delivered_slot": slot,
                    "host_path": host["destination"],
                    "exec_dir": str(directory.relative_to(root / "exec")),
                    "graft_arm_code": (directory / "probe_run.txt").read_text(),
                    "delivered_graft_ev": event,
                    "test_id": source["test_id"],
                    "stage3_imports": source["imports"],
                    "stage3_body": source["body"],
                    "tested_interaction": spec["tested_interaction"],
                    "target_clause": spec["target_clause"],
                }
            )
    write_json(case / "frozen.json", {"case": sid, "probes": probes})


def freeze(run, out, slots):
    plan = read_json(run / "plan/plan.json")
    if plan["method"] != "grounded_suite" or (run / "gen/summary.json").exists():
        raise ValueError("Expected an interrupted grounded_suite run")
    interrupted = {k: "native plan and script present, no D0 result" for k in slots}
    affected = {k.split("/")[0] for k in slots}
    missing = {
        sid
        for sid in plan["cases"]
        if not (run / "gen/cases" / sid / "frozen.json").is_file()
    }
    if missing != affected:
        raise ValueError(f"Interrupted cases differ from requested set: {missing}")
    out.mkdir(parents=True)
    for name in ("plan", "gen"):
        shutil.copytree(run / name, out / name)
    for sid in plan["cases"]:
        selection = read_json(run / "plan/cases" / sid / "selection.json")
        if (
            len(selection) == 1
            and "invalid" in selection[0]
            and not (run / "plan/cases" / sid / "design/parsed.json").exists()
        ):
            plan["failures"][sid] = {
                "stage": "design",
                "reason": selection[0]["invalid"],
            }
    for sid in affected:
        freeze_case(out / "gen/cases" / sid, interrupted)
    write_json(out / "plan/plan.json", plan)
    write_json(out / "gen/summary.json", {"source": str(run), "errors": interrupted})


def count_receipts(run, plan):
    """Only count actual requests and attempts. The interrupted clock is unavailable."""
    origin = read_json(run / "gen/summary.json")
    if not origin["errors"] or (run / "gen/timing.json").exists():
        raise ValueError("Expected a separately frozen interrupted run")
    model = plan["model"]
    design = requests(run / "plan", model)
    gen = requests(run / "gen", model)
    cases, missing = [], set()
    for sid in plan["cases"]:
        slots = audit_slots(run / "gen/cases" / sid, allow_fewer=True, model=model)
        for s in slots:
            if s["align_status"] == "missing_d0_receipt":
                missing.add(f"{sid}/{s['slot_rank']}")
        cases.append(
            {
                "case": sid,
                "plan_requests": design[sid],
                "gen_requests": gen[sid],
                "slots": len(slots),
                "attempts": sum(s["attempts"] for s in slots),
                "admitted": sum(s["status"] == "admitted" for s in slots),
            }
        )
    if missing != set(origin["errors"]):
        raise ValueError("Interrupted attempts do not match the declared set")
    return {
        "model": model,
        "effort_fields_absent": True,
        "max_attempts_per_case": max(c["attempts"] for c in cases),
        "native_attempts": sum(c["attempts"] for c in cases),
        "requests": {"plan": design.total(), "gen": gen.total()},
        "peak": None,
        "wall_s": None,
        "mean_with_shared_s": None,
    }, cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--interrupted", nargs="+", required=True, metavar="CASE/SLOT")
    args = parser.parse_args()
    freeze(args.run, args.out, args.interrupted)
