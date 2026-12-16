"""Ablate grounded calls in the same frozen candidate lists."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.ecgc_20261215.interaction_basis import (
    extend,
    interleave,
)


def merge(job):
    sid, path, panel, first, supplement, review, out = job
    workspace = read_json(panel / sid / "workspace.json")
    fixed, extra, independent = [
        read_json(d / sid / "choices.json") for d in (first, supplement, review)
    ]
    materials = read(Path(path) / "pool.pkl.gz")
    for flag in [False, True]:
        slots = interleave(
            workspace,
            materials["sites"],
            materials["issue"],
            extra,
            independent,
            prioritize_joins=flag,
        )
        dest = out / ("joins" if flag else "plain") / sid
        write_json(dest / "choices.json", extend(fixed, slots))
        for row in slots:
            if row["join"]:
                print(sid, row["proposal"], row["proposal_rank"], row["join"])


def run(panel, first, supplement, review, out):
    out.mkdir()
    write_json(out / "batch.json", {k: str(p) for k, p in locals().items()})
    jobs = [
        (sid, path, panel, first, supplement, review, out)
        for sid, path in read_json(panel / "sources.json").items()
    ]
    with ProcessPoolExecutor(3) as workers:
        list(workers.map(merge, jobs))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("panel", "first", "supplement", "review", "out"):
        parser.add_argument(key, type=Path)
    run(**vars(parser.parse_args()))
