"""Make an explicit batch from frozen coarse decisions, without re-asking successes."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_completion_20261215.prepare import render
from experiments.behavioral_masking.ecgc_order_20261216.agenda import assigned
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    location,
    old,
)


def bindings(panel, waves):
    current = assigned(waves)
    decisions = {}
    for sid in panel["cases"]:
        _, d = current[Path("coarse") / "requests" / sid]
        if (d / "decision.json").is_file() and read(d / "http.json")["status"] == 200:
            decisions[sid] = read(d / "decision.json")
    return current, decisions


def main(panel, out, *waves):
    raw = read(panel / "inputs.json")
    out.mkdir()
    current, decisions = bindings(raw, waves)
    jobs = [
        j
        for j, d in current.values()
        if (d / "http.json").is_file() and read(d / "http.json")["status"] == 429
    ]
    for sid in raw["primary"]:
        if sid not in decisions or "invalid" in decisions[sid]:
            continue
        prompt = render(raw["cases"][sid], decisions[sid])
        q = read(old("trial") / "requests" / sid / "P1" / "request.json")
        assert q["messages"][0]["content"] == raw["writer"]
        q["messages"][1]["content"] = prompt
        for rep in (1, 2):
            row = {
                "sid": sid,
                "rep": rep,
                "rank": 1,
                "arms": ["K"],
                "text": prompt,
                "history": None,
            }
            job = {"group": "coarse_author", "sid": sid, "row": row}
            if location(Path(), job) in current:
                continue
            req = location(out, job) / "request.json"
            save(req, q)
            jobs.append({**job, "request": str(req)})
    save(out / "pending.json", jobs)
    for j in jobs:
        print(location(Path(), j))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
