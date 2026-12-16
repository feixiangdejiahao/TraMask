"""Replay static port selection on the frozen pool without reference artifacts."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import monotonic

from eviweave.artifacts import write_json
from eviweave.port_edits import rank_port_edits
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read


def run_case(path, out):
    start = monotonic()
    pool = read(path)
    choices = rank_port_edits(
        pool["material"], pool["sites"], pool["qualified"], pool["issue"], pool["patch"]
    )
    write_json(out / path.parent.name / "choices.json", choices)
    return path.parent.name, {
        "n": len(choices),
        "seconds": round(monotonic() - start, 3),
    }


def run(out, workers):
    paths = sorted(POOL.glob("*/pool.pkl.gz"), key=lambda p: -p.stat().st_size)
    assert len(paths) == 36
    out.mkdir()
    start = monotonic()
    with ProcessPoolExecutor(workers) as executor:
        jobs = [executor.submit(run_case, p, out) for p in paths]
        cases = dict(job.result() for job in jobs)
    write_json(
        out / "summary.json",
        {
            "source": str(POOL),
            "seconds": monotonic() - start,
            "cases": cases,
            "unavailable": {"S062": 0},
        },
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--workers", type=int, default=3)
    args = p.parse_args()
    run(args.out, args.workers)
