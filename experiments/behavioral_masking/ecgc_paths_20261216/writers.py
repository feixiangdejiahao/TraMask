"""Freeze native author requests. Historical outcome labels are not inputs."""

import sys
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_order_20261216.agenda import (
    ROOT,
    assigned,
    new,
)
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    location,
    old,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def prepare(panel, out, *cases, arm="V"):
    out.mkdir()
    work = {sid: int(rank) for sid, rank in (key.split("/") for key in cases)}
    slots = load_delivered_only_context(list(work))
    answers = assigned(sorted(ROOT.glob(new("wave_r*").name)))
    reused = []
    jobs = []
    for sid, rank in work.items():
        slot = slots[sid]["__delivered_slot__"]
        choice = read(panel / sid / "choices.json")[rank - 1]
        assert choice["rank"] == rank and rank <= 10
        dest = slot["files"][0]["destination"]
        system, body = writer_input(
            read(panel / sid / "uses.json"),
            choice,
            dest,
            detect_slot_runner(dest, slot["command"]),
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
        for rep in (1, 2):
            row = {
                "sid": sid,
                "rank": rank,
                "rep": rep,
                "text": text,
                "arms": [arm],
                "history": None,
            }
            job = {"group": "paths", "sid": sid, "row": row}
            path = location(out, job) / "request.json"
            save(path, q)
            origin = Path("requests") / sid / f"N{rep}"
            d = old("native") / origin
            if "native" / origin in answers:
                d = answers["native" / origin][1]
            if (d / "request.json").exists() and read(d / "request.json") == q:
                assert read(d / "http.json")["status"] == 200
                reused.append({"job": job, "directory": str(d)})
            else:
                jobs.append({**job, "request": str(path)})
    save(out / "pending.json", sorted(jobs, key=lambda j: j["row"]["rep"]))
    save(out / "reused.json", reused)
    print(len(jobs), "new", len(reused), "identical")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:])
