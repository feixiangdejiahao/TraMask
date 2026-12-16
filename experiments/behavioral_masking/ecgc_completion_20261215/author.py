"""Pair the static and single completion arms. Absent instructions consume their slot."""

import random
import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_completion_20261215.prepare import render
from experiments.behavioral_masking.ecgc_guidance_20261215.run import (
    execute,
    ranked_prompt,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def schedule(cases, choices):
    rows = []
    skipped = {}
    shared = []
    if choices is not None:
        assert cases.keys() == choices.keys()
    for sid, item in cases.items():
        if choices is None:
            text, arm = item["pure"], "P"
        else:
            r = choices[sid]
            if "invalid" in r:
                skipped[sid] = r
                continue
            text, arm = render(item, r), "L"
            if text == item["pure"]:
                shared.append(sid)
                continue
        for rep in (1, 2):
            rows.append(
                {
                    "sid": sid,
                    "rep": rep,
                    "text": text,
                    "arms": [arm],
                    "rank": 1,
                    "history": None,
                }
            )
    random.Random(3881).shuffle(rows)
    return rows, skipped, shared


def main(panel, mode, out, *paths):
    raw = read_json(panel / "inputs.json")
    cases = raw["cases"]
    out.mkdir()
    ctx = load_delivered_only_context(list(cases))
    slots = {s: r["__delivered_slot__"] for s, r in ctx.items()}
    system = raw["writer"]
    if mode in ("plan", "source"):
        (plans,) = paths
        rows, skipped, shared = schedule(cases, read_json(plans / "choices.json"))
        if mode == "source":
            for row in rows:
                row["arms"] = ["X"]
        write_json(out / "skipped.json", skipped)
        write_json(out / "shared.json", shared)
    elif mode == "protocol":
        from eviweave.relation_probe import SYSTEM

        system = SYSTEM
        rows = [
            {
                "sid": s,
                "rep": rep,
                "text": cases[s]["pure"],
                "arms": ["T"],
                "rank": 1,
                "history": None,
            }
            for s in ("S030", "S072")
            for rep in (1, 2)
        ]
    elif mode == "pure":
        dev, prior, scope = paths
        rows, _, _ = schedule(cases, None)
        for row in read_json(scope / "plan.json"):
            if row["sid"] == "S038" and row["arms"] == ["G"]:
                rows.append(dict(row, arms=["Q"], history=None))
        # Every novel ranked path on these cases, separately from the fixed pairs.
        for sid, slot in slots.items():
            paths = [r["path"] for r in read_json(prior / sid / "choices.json")]
            for r in read_json(dev / sid / "choices.json"):
                if r["path"] in paths:
                    continue
                rank = r["rank"]
                text = ranked_prompt(dev, sid, rank, slot)
                for rep in (1, 2):
                    rows.append(
                        {
                            "sid": sid,
                            "text": text,
                            "arms": [f"R{rank}"],
                            "rep": rep,
                            "rank": rank,
                            "history": None,
                        }
                    )
    else:
        raise ValueError(mode)
    rows.sort(key=lambda r: r["rep"])
    write_json(out / "plan.json", rows)
    if mode in ("plan", "source"):
        execute(out, slots, rows, maximum=1, initial=1, system=system, interval=30)
    else:
        execute(out, slots, rows, maximum=3, initial=2, system=system)


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], *map(Path, sys.argv[3:]))
