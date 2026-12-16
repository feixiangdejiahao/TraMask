"""Export completed new probes with opaque IDs. Collect no labels here."""

import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_guidance_20261215.blind import (
    anonymous,
    identity,
    observe,
)
from experiments.behavioral_masking.ecgc_order_20261216.agenda import (
    assigned,
    author_groups,
)
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import WRITERS


def trials(waves):
    current = assigned(waves)
    for group, folder in author_groups():
        for r in read(folder / "plan.json"):
            rel = Path("requests") / r["sid"] / identity(r)
            d = folder / rel
            if Path(group) / rel not in current:
                yield group, r, d, group not in WRITERS
    for job, d in current.values():
        if job["row"]:
            yield job["group"], job["row"], d, True


def mask(group, r):
    return sha256((group + anonymous(r)).encode()).hexdigest()[:12]


def publish(out, *waves):
    out.mkdir()
    with TemporaryDirectory() as temp:
        for group, r, d, fresh in trials(waves):
            if (
                not fresh
                or not (d / "frozen.json").exists()
                or read(d / "http.json")["status"] != 200
            ):
                continue
            if (
                read(d / "trial.json")["ok"]
                and not (d / "run" / "summary.json").exists()
            ):
                continue
            token = mask(group, r)
            base = Path(temp) / token
            sid = r["sid"]
            save(base / "plan.json", [r])
            target = base / "requests" / sid / identity(r)
            target.parent.mkdir(parents=True)
            target.symlink_to(d.resolve(), target_is_directory=True)
            observe(base, base / "blind")
            save(
                out / sid / (token + ".json"),
                read(base / "blind" / sid / (anonymous(r) + ".json")),
            )


if __name__ == "__main__":
    publish(*map(Path, sys.argv[1:]))
