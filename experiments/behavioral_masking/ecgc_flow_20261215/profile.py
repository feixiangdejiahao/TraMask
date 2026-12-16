"""Count paths at each boundary without looking at task outcomes."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.observation_gaps import HOSTS
from eviweave.path_selection import analyze
from eviweave.script_observations import script_observations
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import materials


def profile(job):
    src, sid, dest = job
    pool, ws, m, obs = materials(src, sid)
    study = {}
    sources = interface_sources(pool["material"], BlobStore(m.parent / "blobs"))
    index, _, reps, _ = analyze(
        ws,
        pool["material"],
        pool["sites"],
        pool["prior"],
        pool["issue"],
        sources,
        issues=[],
        observed=obs,
        study=study,
    )
    links = [
        p
        for p in index.routes
        if p.calls[0][0].startswith("U") and index.uses[p.calls[0][0]]["kind"] in HOSTS
    ]
    execution = script_observations(m, obs, index.programs, indices=ws["indices"])
    evidence = {index.labels[i]: run for i, run in execution.items()}
    slots = Counter(k for p in links for k in p.kinds)
    reads = sum(len(run["observations"]) for runs in evidence.values() for run in runs)
    write_json(dest / sid / "runs.json", evidence)
    write_json(dest / sid / "paths.json", [asdict(p) for p in links])
    write_json(dest / sid / "program.json", reps)
    return sid, dict(
        links=len(links),
        **slots,
        multi=sum(len(p.slots) > 1 for p in links),
        reads=reads,
        candidates=study["raw"],
        distinct=len(reps),
    )


def main(src, dest):
    dest.mkdir()
    cases = read_json(src / "inputs.json")["cases"]
    with ProcessPoolExecutor(10) as workers:
        rows = dict(workers.map(profile, [(src, s, dest) for s in cases]))
    write_json(dest / "summary.json", rows)
    print(sum((Counter(row) for row in rows.values()), Counter()))


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
