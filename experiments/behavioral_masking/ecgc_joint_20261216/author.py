"""Freeze one or more independent author requests for selected paths. Never send."""

import argparse
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import writer_input
from eviweave.path_trace import trace_requirements
from eviweave.probe import detect_slot_runner
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import location
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def prepare(panel, out, *cases, repeats=1):
    requested = [(sid, int(rank)) for sid, rank in (item.split("/") for item in cases)]
    if len(set(requested)) != len(cases) or repeats < 1:
        raise ValueError("Choose distinct positions and at least one repetition")
    slots = load_delivered_only_context(sorted({sid for sid, _ in requested}))
    out.mkdir()
    jobs = []
    for sid, rank in requested:
        choice = read_json(panel / sid / "choices.json")[rank - 1]
        assert 1 <= rank <= 10 and rank == choice["rank"] and "invalid" not in choice
        slot = slots[sid]["__delivered_slot__"]
        dest = slot["files"][0]["destination"]
        system, body = writer_input(
            read_json(panel / sid / "uses.json"),
            choice,
            dest,
            detect_slot_runner(dest, slot["command"]),
            witness=True,
        )
        text = redact(body)
        q = {
            "model": llm.XMCP_FLASH,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "stream": False,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": text},
            ],
        }
        for rep in range(1, repeats + 1):
            row = {
                "sid": sid,
                "rank": rank,
                "rep": rep,
                "text": text,
                "arms": [f"J{rank}_"],
                "history": None,
                "requirements": trace_requirements(choice["path"]),
            }
            job = {"group": "paths", "sid": sid, "row": row}
            path = location(out, job) / "request.json"
            write_json(path, q)
            jobs.append({**job, "request": str(path)})
    write_json(out / "pending.json", sorted(jobs, key=lambda j: j["row"]["rep"]))
    print(len(jobs), "new")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("cases", nargs="+")
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    prepare(args.panel, args.out, *args.cases, repeats=args.repeats)
