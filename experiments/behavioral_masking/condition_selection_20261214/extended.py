"""Freeze only optional source additions for quick ranking comparisons."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.condition_sources import interfaces
from eviweave.validation_sessions import sessions
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    TRIALS,
    read,
)


def run(file, out):
    d = read(file)
    case = d["case"]
    data = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
    additions = list(sessions(data["actions"], d["sources"], d["material"]))
    issues = []
    additions.extend(
        interfaces(
            d["material"],
            d["eligible"],
            d["sources"],
            d["submitted"],
            d["issue"],
            d["patch"],
            issues,
        )
    )
    write_json(out / (case["trial"] + ".issues.json"), issues)
    write_json(out / (case["trial"] + ".json"), additions)
    return len(additions)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--domain", type=Path, default=Path(f"{ROOT}_domain_r01"))
    args = p.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(12) as pool:
        jobs = [
            pool.submit(run, f, args.out)
            for f in sorted(
                args.domain.glob("*.json.gz"), key=lambda p: -p.stat().st_size
            )
        ]
        print(len(jobs), sum(j.result() for j in jobs))
