"""Hide rank, version, response and generation history from the execution review."""

import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_guidance_20261215.blind import (
    anonymous,
    identity,
    observe,
)
from experiments.behavioral_masking.ecgc_order_20261216.agenda import assigned
from experiments.behavioral_masking.ecgc_order_20261216.packets import mask


def cases(waves, plans):
    for plan in plans:
        for item in read(plan / "reused.json"):
            job = item["job"]
            d = Path(item["directory"])
            row = dict(job["row"], arms=["N"])
            if read(d / "trial.json")["ok"]:
                (obs,) = (d / "run").rglob("observation.json")
                row["rank"] = int(obs.parents[2].name[1:])
            yield job, d, row, True
    for job, d in assigned(waves).values():
        if not (d / "frozen.json").is_file() or read(d / "http.json")["status"] != 200:
            continue
        if read(d / "trial.json")["ok"] and not (d / "run/summary.json").is_file():
            continue
        yield job, d, job["row"], False


def export(out, waves, plans):
    out.mkdir()
    with TemporaryDirectory() as temp:
        for job, d, row, _ in cases(waves, plans):
            token = mask(job["group"], job["row"])
            sid = job["sid"]
            base = Path(temp) / token
            save(base / "plan.json", [row])
            target = base / "requests" / sid / identity(row)
            target.parent.mkdir(parents=True)
            target.symlink_to(d.resolve(), target_is_directory=True)
            observe(base, base / "blind")
            save(
                out / sid / (token + ".json"),
                read(base / "blind" / sid / (anonymous(row) + ".json")),
            )
            print(sid, token)


if __name__ == "__main__":
    out, *dirs = map(Path, sys.argv[1:])
    export(
        out,
        [d for d in dirs if (d / "batch.json").is_file()],
        [d for d in dirs if (d / "reused.json").is_file()],
    )
