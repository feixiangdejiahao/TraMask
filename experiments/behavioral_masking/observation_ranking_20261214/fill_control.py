"""Matched-count control for the gain due purely to filling vacant slots."""

import argparse
import gzip
import json
from pathlib import Path

from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    NAMES,
    RUN,
    rows,
    save,
)


def compare(file, count):
    with gzip.open(file) as stream:
        data = json.load(stream)
    case = data["case"]
    programs = data["material"]
    selected = [c for c in data["candidates"] if c["B"] is not None]
    offers = []
    for q in data["qualified"]:
        if q.get("returned_consumer_only"):
            continue
        a, b = q["a"], q["b"]
        offers.append(
            (-len(q["common"]), q["bytes"], programs[a]["id"], programs[b]["id"], a, b)
        )
    donors = {r["B"] for r in selected}
    seen = {frozenset((r["A"], r["B"])) for r in selected}
    added = []
    for _, size, a, b, i, j in sorted(offers):
        if b in donors or frozenset((a, b)) in seen:
            continue
        donors.add(b)
        seen.add(frozenset((a, b)))
        added.append(
            {
                "model": NAMES[case["model"]],
                "trial": case["trial"],
                "rank": len(selected) + len(added) + 1,
                "A": a,
                "B": b,
                "a_index": i,
                "b_index": j,
                "bytes": size,
                "a_name": programs[i]["name"],
                "b_name": programs[j]["name"],
            }
        )
        if len(added) == count:
            break
    assert len(added) == count
    return added


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    names = {v: k for k, v in NAMES.items()}
    records = []
    for r in rows(args.evaluation / "ranking.tsv"):
        count = int(r["added"])
        if count:
            path = (
                Path(f"{RUN}_static_r02")
                / names[r["model"]]
                / (r["trial"] + ".json.gz")
            )
            records.extend(compare(path, count))
    save(args.out / "control.tsv", records)
