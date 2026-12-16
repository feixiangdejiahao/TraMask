"""Freeze new real Top10 witnesses independently of the historical pair trials."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner
from eviweave.relation_probe import OBSERVE
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.run import execute
from experiments.behavioral_masking.ecgc_guidance_20261215.verify import timing
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def main(replay, domain, out):
    cases = read_json(replay / "summary.json")
    assert len(cases) == 36
    for sid in cases:
        choices = read_json(replay / sid / "choices.json")
        assert len(choices) <= 10
        for r in choices:
            assert r.pop("candidate") == f"G{r['rank']}"
        assert choices == read_json(domain / sid / "choices.json"), sid
        uses = read_json(replay / sid / "uses.json")
        actual = {u["label"]: u["id"] for u in uses if not u["label"].startswith("D")}
        expected = {u["label"]: u["id"] for u in read_json(domain / sid / "uses.json")}
        assert actual == expected, sid

    # Rank selection is post-hoc verification, never input to the ranker.
    selected = {"S005": 5, "S020": 2, "S042": 3, "S083": 1}
    rows = []
    ctx = load_delivered_only_context(list(selected))
    slots = {s: r["__delivered_slot__"] for s, r in ctx.items()}
    for rep in (1, 2):
        for sid, rank in selected.items():
            slot = slots[sid]
            dest = slot["files"][0]["destination"]
            choice = read_json(replay / sid / "choices.json")[rank - 1]
            system, body = writer_input(
                read_json(replay / sid / "uses.json"),
                choice,
                dest,
                detect_slot_runner(dest, slot["command"]),
            )
            assert system == OBSERVE and choice["rank"] == rank
            rows.append(
                {
                    "sid": sid,
                    "rep": rep,
                    "text": redact(body),
                    "arms": ["N"],
                    "rank": rank,
                    "history": None,
                }
            )
    out.mkdir()
    write_json(out / "profile.json", timing(replay))
    write_json(out / "plan.json", rows)
    execute(out, slots, rows, maximum=1, initial=1, system=OBSERVE, interval=30)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
