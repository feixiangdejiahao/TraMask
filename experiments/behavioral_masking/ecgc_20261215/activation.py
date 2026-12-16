"""Measure the additional preconditions recovered from both source closures."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.activation import preserve_activation
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.combination_pool_20261215.project import read


def freeze(job):
    path, source, dest = job
    rows = read_json(source / "choices.json")
    new = preserve_activation(rows, read(Path(path) / "pool.pkl.gz")["material"])
    write_json(dest / "choices.json", new)
    return dest.name, [
        a["rank"] for a, b in zip(rows, new, strict=True) if a["keep"] != b["keep"]
    ]


def run(panel, ranking, out):
    out.mkdir()
    with ProcessPoolExecutor(4) as pool:
        added = dict(
            pool.map(
                freeze,
                [
                    (p, ranking / s, out / s)
                    for s, p in read_json(panel / "sources.json").items()
                ],
            )
        )
    write_json(
        out / "batch.json",
        {"panel": str(panel), "ranking": str(ranking), "changed": added},
    )
    print(sum(map(len, added.values())), {k: v for k, v in added.items() if v})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for k in ("panel", "ranking", "out"):
        p.add_argument(k, type=Path)
    run(**vars(p.parse_args()))
