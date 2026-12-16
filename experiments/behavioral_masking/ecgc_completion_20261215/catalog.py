"""Rebuild full catalogs from the same external delivery snapshots."""

import gzip
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import read_rows
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    SNAPS,
    TRIALS,
    catalog,
)


def measure(case, trial, snap, out):
    t = time.monotonic()
    key, _, _, _, _, _, full = catalog(case, trial, snap, out)
    with gzip.open(out / key / "catalog.pkl.gz", "wb", compresslevel=1) as stream:
        pickle.dump(full, stream)
    return key, round(time.monotonic() - t, 3)


def main(covered, panels, out):
    subset = [
        r["id"] for r in read_rows(covered / "coverage.tsv") if r["group"] == "clear"
    ]
    assert len(subset) == 110
    folders = read_json(panels / "inputs.json")["cases"]
    all_rows = deliveries()
    existing = {c["trial"] for c in read_json(TRIALS / "trials.json")}
    snapshots = {f.name: f for d in SNAPS for f in d.glob("*.json.gz")}
    jobs = []
    for sid in subset:
        c = all_rows[sid]
        name = c["trial"] + ".json.gz"
        if c["trial"] in existing:
            trial, snap = TRIALS / c["model"] / name, snapshots[name]
        else:
            trial = TRIALS.parent / "20261215_ecgc_all_inputs_r01" / c["model"] / name
            snap = TRIALS.parent / "20261215_ecgc_all_snapshot_r01" / name
        assert trial.is_file() and snap.is_file()
        cost = read_json(Path(folders[sid]) / "stats.json")["prepare_s"]
        jobs.append((cost, c, trial, snap))
    out.mkdir()
    with ProcessPoolExecutor(12) as workers:
        runs = [
            workers.submit(measure, c, trial, snap, out)
            for _, c, trial, snap in sorted(jobs, key=lambda x: -x[0])
        ]
        times = {}
        for job in as_completed(runs):
            k, seconds = job.result()
            times[k] = seconds
            print(len(times), k, seconds, flush=True)
    assert set(times) == set(subset)
    write_json(out / "times.json", times)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
