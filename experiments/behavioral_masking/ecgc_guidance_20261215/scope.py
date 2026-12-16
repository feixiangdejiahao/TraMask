"""Independent follow-up on every prompt affected by the scope correction."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_guidance_20261215.run import (
    ROOT,
    execute,
    ranked_prompt,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

PANEL = ROOT / "20261215_ecgc_guidance_panel_r02"
SUCCESSOR = {"N": "F", "D": "G", "E": "H"}


def main(first, before, after, out):
    plan = read_json(first / "plan.json")
    panel = read_json(PANEL / "inputs.json")["cases"]
    ctx = load_delivered_only_context(sorted({r["sid"] for r in plan}))
    slots = {s: r["__delivered_slot__"] for s, r in ctx.items()}
    rows = []
    for r in plan:
        sid, rank = r["sid"], r["rank"]
        for arm in r["arms"]:
            if arm == "N":
                text = ranked_prompt(after, sid, rank, slots[sid])
                a, b = [
                    read_json(d / sid / "choices.json")[rank - 1]
                    for d in (before, after)
                ]
                assert {k for k in a if a[k] != b[k]} <= {"keep"}
            else:
                text = panel[sid]["texts"][arm]
            if text != r["text"]:
                rows.append(dict(r, text=text, arms=[SUCCESSOR[arm]], history=None))
    out.mkdir()
    write_json(out / "plan.json", rows)
    execute(out, slots, rows, maximum=4, initial=3)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
