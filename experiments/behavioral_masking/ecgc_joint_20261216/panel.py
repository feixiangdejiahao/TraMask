"""Freeze or bind exact questions. A mixed panel always reports what was sent."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_joint_20261216.materials import PANEL, inputs
from experiments.behavioral_masking.ecgc_paths_20261216.domain import measure


def one(job):
    key, output, answer = job
    ext = read_json(PANEL / key / "stats.json")["external"]
    _, stats = measure((key, ext, output, answer), load_inputs=inputs)
    rows = read_json(output / key / "choices.json")
    stats.update(bound=answer is not None, invalid=sum("invalid" in r for r in rows))
    if answer is not None:
        assert stats["question"]
    return key, stats


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--only", nargs="+")
    p.add_argument("--answers", nargs="+", type=Path, default=[])
    p.add_argument("--workers", type=int, default=6)
    a = p.parse_args()
    a.out.mkdir()
    cases = a.only or list(read_json(PANEL / "summary.json"))
    answers = {}
    for wave in a.answers:
        for f in wave.glob("*/parsed.json"):
            key = f.parent.name
            assert key in cases and key not in answers
            answers[key] = wave
    with ProcessPoolExecutor(a.workers) as pool:
        results = dict(pool.map(one, [(key, a.out, answers.get(key)) for key in cases]))
    write_json(a.out / "summary.json", results)
