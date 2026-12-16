"""Freeze the interrupted first experiment from original scripts and D0 receipts only.

The first planner demanded exactly ten entries and the writer expected a read
field for every proposal. Recover no slot and never call a model or a runner.
"""

import shutil
import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import select_probe_event
from research.v6_host_graft_20261206.exp_runtime import read_slot_result


def freeze(run, out):
    plan = read_json(run / "plan.json")
    shutil.copytree(run, out)
    errors = {}
    for sid in plan["cases"]:
        case = out / "cases" / sid
        root = case / "agentic_construct"
        checkpoint = read_json(Path(plan["ranked"]) / "cases" / sid / "checkpoint.json")
        probes = []
        for item in read_json(root / "selection.json"):
            i = item["rank"]
            slot = root / "exec" / f"slot_{i:02d}"
            if "read" not in item:
                assert not slot.exists()
                write_json(
                    slot / "discovered_context.json",
                    {
                        "case": sid,
                        "turns": 0,
                        "probe_attempts": [],
                        "plan_error": "missing read",
                    },
                )
                continue
            if (slot / "error.json").exists():
                errors[f"{sid}/{i}"] = read_json(slot / "error.json")["error"]
                continue
            record = read_json(slot / "discovered_context.json")
            for attempt in record["probe_attempts"]:
                path = slot / "exec" / attempt["exec_dir"]
                receipt = read_json(path / "native_delivered/result.json")
                assert receipt["checkpoint"] == checkpoint
                event, status, _ = select_probe_event(read_slot_result(receipt))
                assert status == attempt["align_status"]
                if status.startswith("ok"):
                    cid = attempt["candidate_id"]
                    spec = record["admitted_specs"][cid]
                    probes.append(
                        {
                            "case": sid,
                            "candidate_id": cid,
                            "slot_rank": i,
                            "construct_rank": len(probes) + 1,
                            "delivered_slot": {"checkpoint": checkpoint},
                            "exec_dir": str(path.relative_to(root / "exec")),
                            "graft_arm_code": (path / "probe_run.txt").read_text(),
                            "delivered_graft_ev": event,
                            "tested_interaction": spec["tested_interaction"],
                            "target_clause": spec["target_clause"],
                        }
                    )
        write_json(case / "frozen.json", {"case": sid, "probes": probes})
    write_json(out / "summary.json", {"source": str(run), "errors": errors})


if __name__ == "__main__":
    freeze(Path(sys.argv[1]), Path(sys.argv[2]))
