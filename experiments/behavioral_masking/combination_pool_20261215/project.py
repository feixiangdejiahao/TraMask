"""Project the native order through the same grounded_suite evidence adapter."""

import argparse
import gzip
import json
import pickle
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.context_material import grounded_evidence
from eviweave.material_combinations import VALIDATION_USE
from eviweave.material_io import pair_identity

ROOT = Path("results/behavioral_masking")
POOL = ROOT / "20261215_combination_pool_pool_r01"


def read(path):
    with gzip.open(path) as stream:
        return pickle.load(stream)


def render(pool, pairs):
    programs = pool["material"]
    packages, matches, choices = {}, {}, []
    for rank, row in enumerate(pairs, 1):
        a, b = row["A"], row["B"]
        first, second = programs[a], programs[b]
        ident = pair_identity(first, second)
        packages[ident] = [first, second]
        choices.append(
            dict(A=first["id"], B=second["id"], rank=rank, complete_identity=ident)
        )
        matches[ident] = [dict(origin=VALIDATION_USE, relation=row["link"])]
    # The production reader sees JSON arrays, including multi-part target labels.
    return grounded_evidence(
        pool["issue"],
        choices,
        packages,
        json.loads(json.dumps(matches)),
        method="grounded_suite",
    )


def compact(text):
    return re.sub(r"P[0-9]+\.", "P.", text)


def project(job):
    folder, output = job
    pool = read(folder / "pool.pkl.gz")
    ids = {p["id"]: i for i, p in enumerate(pool["material"])}
    prior = [dict(A=ids[p["A"]], B=ids[p["B"]], link=p) for p in pool["prior"]]
    rendered = render(pool, prior)
    data = []
    for i, pair in enumerate(prior, 1):
        key = pair["A"], pair["B"]
        rank = (
            pool["selected"].index(key) + 1
            if key in pool["selected"] and key not in pool["new_links"]
            else 0
        )
        relation = rendered["relations"].get(str(i), "")
        data.append(
            dict(
                sid=folder.name,
                native=i,
                final=rank,
                a=key[0],
                b=key[1],
                A=pool["material"][key[0]]["name"],
                B=pool["material"][key[1]]["name"],
                fixed=rendered["changes"].get(str(i), ""),
                relation=relation,
            )
        )
    (output / (folder.name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )
    return len(data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir()
    with ProcessPoolExecutor(max_workers=6) as workers:
        print(
            sum(
                workers.map(
                    project,
                    [(p.parent, args.out) for p in sorted(POOL.glob("*/metrics.json"))],
                )
            )
        )
