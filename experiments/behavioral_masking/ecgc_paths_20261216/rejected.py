"""List only unrecovered 429 responses. Dispatch belongs to an explicit new batch."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_order_20261216.agenda import assigned


def collect(out, *waves):
    out.mkdir()
    jobs = [
        j
        for j, d in assigned(waves).values()
        if (d / "http.json").exists() and read(d / "http.json")["status"] == 429
    ]
    save(out / "pending.json", jobs)
    for job in jobs:
        print(job["sid"], job["row"]["rep"])


if __name__ == "__main__":
    collect(*map(Path, sys.argv[1:]))
