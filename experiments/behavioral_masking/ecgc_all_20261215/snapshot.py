"""Recover static inputs for deliveries absent from the frozen trial catalog.

Only the existing Git index readers run inside the local task images. The
recorded shell actions supply text for the lexical analyzer and never run.
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214 import trials
from experiments.behavioral_masking.usage_closure_20261214 import snapshot


def collect(case, inputs, snapshots):
    start = monotonic()
    model, trial, actions, scripts, writes, named = trials.collect(case, inputs)
    if isinstance(named, str):
        raise ValueError(f"{trial} patch mismatch: {named}")  # noqa: TRY004 - collector returns an error message
    # The archived collector has one module-level catalog per process.
    snapshot.TRIALS = inputs
    identity, files, size, errors = snapshot.collect((case, snapshots))
    assert identity == trial
    return {
        "model": model,
        "trial": trial,
        "actions": actions,
        "scripts": scripts,
        "writes": writes,
        "named": named,
        "files": files,
        "bytes": size,
        "decode_errors": errors,
        "seconds": round(monotonic() - start, 3),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("snapshots", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    existing = {r["trial"] for r in read_json(snapshot.TRIALS / "trials.json")}
    jobs = [
        c
        for c in read_json(args.manifest)
        if c["trial"] not in existing and c["trajectory"] is not None
    ]
    assert len(jobs) == len({c["trial"] for c in jobs})
    args.inputs.mkdir()
    args.snapshots.mkdir()
    write_json(args.inputs / "trials.json", jobs)
    stats = []
    with ProcessPoolExecutor(args.workers) as pool:
        futures = [pool.submit(collect, c, args.inputs, args.snapshots) for c in jobs]
        for future in as_completed(futures):
            result = future.result()
            stats.append(result)
            print(len(stats), result["trial"], result["seconds"], flush=True)
    write_json(args.snapshots / "stats.json", sorted(stats, key=lambda r: r["trial"]))
