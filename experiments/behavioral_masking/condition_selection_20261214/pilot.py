"""Offline candidate replay using the same ranking inputs as the semantic search."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.condition_selection import add_donors, choose
from eviweave.material_connection_search import material_roles
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    read,
    read_json,
)


def run(file, out, extras, scope):
    d = read(file)
    programs = list(d["material"])
    analyses = d["analyses"]
    if extras:
        additions = read_json(extras / (d["case"]["trial"] + ".json"))
        if scope == "actions":
            additions = [p for p in additions if p["kind"] == "validation_invocation"]
        add_donors(
            programs,
            analyses,
            d["qualified"],
            set(d["eligible"]),
            additions,
            d["issue"],
            excluded=set(material_roles(programs)["excluded"]),
        )
    prior = [
        dict(r, rank=i)
        for i, r in enumerate((r for r in d["candidates"] if r["B"] is not None), 1)
    ]
    pairs = choose(programs, analyses, d["qualified"], prior, d["issue"])
    rows = [
        {"rank": rank, "a": a, "b": b, "A": programs[a]["id"], "B": programs[b]["id"]}
        for rank, (a, b) in enumerate(pairs, 1)
    ]
    if extras:
        write_json(
            out / (d["case"]["trial"] + ".extras.json"),
            {
                i: programs[i]
                for i in {r[k] for r in rows for k in "ab"}
                if i >= len(d["material"])
            },
        )
    write_json(out / (d["case"]["trial"] + ".json"), rows)
    assert len(rows) <= 10 and len({r["B"] for r in rows}) == len(rows)
    return len(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--domain", type=Path, default=Path(f"{ROOT}_domain_r01"))
    p.add_argument("--extras", type=Path)
    p.add_argument("--workers", type=int, default=14)
    p.add_argument("--scope", choices=("actions", "all"), default="all")
    args = p.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [
            pool.submit(run, f, args.out, args.extras, args.scope)
            for f in sorted(
                args.domain.glob("*.json.gz"), key=lambda p: -p.stat().st_size
            )
        ]
        print(len(jobs), sum(j.result() for j in jobs))
