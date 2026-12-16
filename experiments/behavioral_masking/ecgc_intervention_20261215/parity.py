"""Check the no-model output against the serialized result of choosing all offered IDs."""

from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from sys import argv

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW


def check(job):
    sid, replay, out = job
    pool, ws, _, _, manifest, obs = data(FLOW, sid)
    rows = select(
        ws,
        pool["material"],
        pool["sites"],
        pool["prior"],
        pool["issue"],
        interface_sources(pool["material"], BlobStore(manifest.parent / "blobs")),
        issues=[],
        observed=obs,
    )
    path = out / sid / "choices.json"
    save(path, rows)
    dry = read(replay / sid / "choices.json")
    assert read(path) == [
        {k: v for k, v in r.items() if k != "candidate"} for r in dry
    ], sid
    return sid, len(rows)


if __name__ == "__main__":
    replay, out = map(Path, argv[1:])
    out.mkdir()
    with ProcessPoolExecutor(8) as jobs:
        r = dict(
            jobs.map(
                check, [(s, replay, out) for s in read(FLOW / "inputs.json")["cases"]]
            )
        )
    print(len(r), sum(r.values()))
    save(out / "summary.json", r)
