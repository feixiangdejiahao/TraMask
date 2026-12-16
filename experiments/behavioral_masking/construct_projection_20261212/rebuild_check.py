"""Offline control for a frozen test that imports generated code in its native runner."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    replay_one,
)
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_dir", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--rank", type=int, required=True)
    parser.add_argument("--build", required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    probe = read_json(args.case_dir / "frozen.json")["probes"][args.rank - 1]
    history, _ = load_evaluation_context()
    slots = {}
    for side in ("delivered", "reference"):
        slot = slot_for(args.case_dir.name, side, history)
        slots[side] = {**slot, "build_commands": [args.build]}
    write_json(
        args.out / "plan.json",
        {"case_dir": str(args.case_dir), "rank": args.rank, "build": args.build},
    )
    row = replay_one(args.case_dir, args.out, slots, args.rank, probe)
    print(row["delivered_status"], row["ref_status"], row["reproduced_delivered"])
