"""Post hoc mechanism checks on manually supplied programs, excluded from scoring."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    _observe,
)
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.exp_runtime import run_in_slot


def diagnose(source, out, history):
    sid = source.stem
    slots = {s: slot_for(sid, s, history) for s in ("delivered", "reference")}
    slot = slots["delivered"]
    imports, body = source.read_text().split("\n\n", 1)
    wrapped = wrap_stage3_atomic_test(
        {"imports": imports, "body": body},
        slot_dest=slot["files"][0]["destination"],
        slot_cmd=slot["command"],
    )
    if not wrapped["ok"]:
        raise ValueError(f"{source}: {wrapped['reason']}")
    observations = {}
    for stage, side in (("D0", "delivered"), ("D", "delivered"), ("R", "reference")):
        run = run_in_slot(slots[side], side, wrapped["code"], out / sid / stage, None)
        event, status = _observe(run)
        observations[stage] = {"status": status, "event": event}
    write_json(out / sid / "observations.json", observations)
    return {stage: obs["status"] for stage, obs in observations.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("sources", type=Path, nargs="+")
    args = parser.parse_args()
    args.out.mkdir()
    history, _ = load_evaluation_context()
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {
            s.stem: pool.submit(diagnose, s, args.out, history) for s in args.sources
        }
        statuses = {sid: job.result() for sid, job in jobs.items()}
    write_json(args.out / "summary.json", {"manual": True, "statuses": statuses})
    print(statuses)
