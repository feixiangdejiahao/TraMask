"""Profile possible prior-handle reads before replacement across full catalogs."""

import gzip
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.field_lifetimes import replacement_paths
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data


def run(job):
    key, folder = job
    if folder:
        with gzip.open(folder / key / "catalog.pkl.gz", "rb") as stream:
            ws, _, _, _, _, sources = pickle.load(stream)
    else:
        pool, ws, _, _, manifest, _ = data(FLOW, key)
        sources = interface_sources(
            pool["material"], BlobStore(manifest.parent / "blobs")
        )
    paths, issues = replacement_paths(ws["uses"], sources)
    if paths or issues:
        print(key, len(paths), len(issues), flush=True)
    return key, {"paths": paths, "issues": issues}


def main(folder, out):
    out.mkdir()
    jobs = [(k, None) for k in read_json(FLOW / "inputs.json")["cases"]]
    jobs.extend((k, folder) for k in read_json(folder / "times.json"))
    with ProcessPoolExecutor(6) as workers:
        result = dict(workers.map(run, jobs))
    write_json(out / "cohort.json", result)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
