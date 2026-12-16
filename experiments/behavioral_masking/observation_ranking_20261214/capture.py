"""Collect inputs for replay at the November native nomination boundary."""

import argparse
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from sys import monitoring

from eviweave.artifacts import read_json
from eviweave.validation_use import rank_validation_uses
from experiments.behavioral_masking.observation_ranking_20261214.replay import (
    CASES,
    TOP,
    VALIDATION_USE,
    cost,
    search,
)
from research.v6_host_graft_20261206.case_inputs import upstream_pair_file


@contextmanager
def collect_inputs(data):
    def collect(code, offset, result):
        recorded = sys._getframe(1).f_locals
        data.update(
            material=recorded["material"],
            qualified=recorded["qualified"],
            analyses=[
                {"occurrences": a["occurrences"], "issues": a["issues"]}
                for a in recorded["analyses"]
            ],
            candidates=result["candidates"],
            attachments=result["execution_attachments"],
        )

    monitoring.use_tool_id(3, "capture_observations")
    monitoring.register_callback(3, monitoring.events.PY_RETURN, collect)
    monitoring.set_local_events(
        3, rank_validation_uses.__code__, monitoring.events.PY_RETURN
    )
    try:
        yield
    finally:
        monitoring.set_local_events(3, rank_validation_uses.__code__, 0)
        monitoring.register_callback(3, monitoring.events.PY_RETURN, None)
        monitoring.free_tool_id(3)


def capture(sid, out):
    portfolio = TOP / sid / "portfolio/cases" / sid
    rankings = read_json(portfolio / "rankings.json")
    native = rankings.pop(VALIDATION_USE)
    data = {
        "choices": read_json(portfolio / "choices.json"),
        "transfers": [r for rows in rankings.values() for r in rows],
        "original": native,
    }
    task = read_json(upstream_pair_file(sid, 1))
    if "input_scope" in task:
        data = {"scope": task["input_scope"], "choices": data["choices"]}
    else:
        with collect_inputs(data):
            search(sid, task)
    with gzip.open(out / f"{sid}.json.gz", "xt", compresslevel=1) as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
    return sid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=19)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    queue = sorted(CASES, key=cost, reverse=True)
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        jobs = [workers.submit(capture, sid, args.out) for sid in queue]
        for done in as_completed(jobs):
            print(done.result(), flush=True)
