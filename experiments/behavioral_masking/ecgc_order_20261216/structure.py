"""Send the original author the local edit inferred from recursive object use."""

import json
import sys
from copy import deepcopy
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    location,
    old,
)

INSTRUCTION = """STATIC MATCH
Use A as the host. Keep its constructor argument as the control. In the variant, replace only the subtree at the given path in that argument by the proposed subtree. Keep all surrounding structure and the original bindings of the host.
Use the same supplied observation input in both rows. Observe construction first and then apply A's original reader to that input if construction succeeds. Record where an exception interrupts the observation. The local edit and the input come from aligning a repeated reference with another structure and its observed use in B. No outcome is assumed."""


def material(facts, proposal):
    host, donor = (facts[i] for i in proposal["facts"])
    index = proposal["input"]["read"]
    assert host["reads"][index]["at"] == proposal["host_read"]
    assert (
        donor["reads"][proposal["from_input"]["read"]]["at"] == proposal["donor_read"]
    )
    value = deepcopy(host["reads"][index]["value"])
    node = value
    *path, end = proposal["input"]["path"]
    for key in path:
        node = node[key]
    node[end] = proposal["from_input"]["terminal"]
    return {
        "path": proposal["site"],
        "original": proposal["before"],
        "replacement": proposal["after"],
        "observation input": value,
    }


def prepare(panel, fixed, out):
    raw = read(panel / "inputs.json")
    out.mkdir()
    jobs = []
    for sid, data in read(fixed).items():
        for rank, proposal in enumerate(data["proposals"], 1):
            edit = material(data["facts"], proposal)
            prompt = "\n\n".join(
                (raw["cases"][sid]["author"], INSTRUCTION, json.dumps(edit))
            )
            q = read(old("trial") / "requests" / sid / "P1" / "request.json")
            assert q["messages"][0]["content"] == raw["writer"]
            q["messages"][1]["content"] = prompt
            for rep in (1, 2):
                row = {
                    "sid": sid,
                    "rank": rank,
                    "rep": rep,
                    "arms": ["Z"],
                    "text": prompt,
                    "history": None,
                }
                job = {"group": "structure_author", "sid": sid, "row": row}
                req = location(out, job) / "request.json"
                save(req, q)
                jobs.append({**job, "request": str(req)})
    save(out / "pending.json", jobs)
    for j in jobs:
        print(location(Path(), j))


if __name__ == "__main__":
    prepare(*map(Path, sys.argv[1:]))
