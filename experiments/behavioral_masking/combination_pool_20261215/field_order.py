"""Counterfactual replay of the repository's portfolio selector on field edits."""

import argparse
import json
import re
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from project import POOL, ROOT, read

from eviweave.grounded_uses import uses
from eviweave.material_io import material_bytes
from eviweave.material_rank_fusion import select_material_portfolio
from eviweave.program_ranking import _terms
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

FIELDS = ROOT / "20261215_combination_fields_r01"
ORDERS = ROOT / "20261215_combination_pool_orders_r01"


def shared_reads(pool, x):
    # Distinct observation expressions containing a term of the changed field.
    raw = pool["material"][x["a"]]["text"].encode()
    name = _terms(x["name"])
    reads = {raw[start:end].decode() for start, end in x["reads"]}
    return len([r for r in reads if name & _terms(r)])


def offer_order(pool, rows, aligned):
    # Same experiment as the archived interleaving baseline. One queue per field.
    programs = pool["material"]
    sizes = {
        i: material_bytes(programs[i]) for i in {x[k] for x in rows for k in ("a", "b")}
    }
    queues = defaultdict(list)
    for x in rows:
        a, b = x["a"], x["b"]
        group = x["api"], x["slot"], x["name"]
        queues[group].append(
            dict(x, A=programs[a]["id"], B=programs[b]["id"], bytes=sizes[a] + sizes[b])
        )
    for rows in queues.values():
        rows.sort(
            key=lambda x: (
                -shared_reads(pool, x) if aligned else 0,
                x["bytes"],
                x["A"],
                x["B"],
            )
        )
    # A given edit in its original context can have many equivalent donors.
    # Retain the first compatible one, without spending a second evidence slot.
    seen = set()
    shortlist = defaultdict(list)
    for x in select_material_portfolio(queues, budget=sum(map(len, queues.values()))):
        key = x["a"], tuple(x["field_range"]), x["edited"]
        if key in seen:
            continue
        seen.add(key)
        shortlist[x["origin"]].append(x)
    return select_material_portfolio(shortlist, budget=10)


def guidance(row, rank, items):
    raw = items[row["a"]]["text"].encode()
    other = items[row["b"]]["text"].encode()
    lo, hi = row["field_range"]
    start, end = row["donor_range"]
    a = raw[:lo].count(b"\n") + 1
    b = other[:start].count(b"\n") + 1
    reads = sorted(set(raw[:i].count(b"\n") + 1 for i, _ in row["reads"]))
    return (
        f"Keep P{rank}.A L{a} {row['api']} and its surrounding setup. At {row['slot']} "
        f"replace only {raw[lo:hi].decode()} with P{rank}.B L{b} {other[start:end].decode()}. "
        f"Compare A before and after the change using the same reads. Check relevance at "
        + ", ".join(f"P{rank}.A L{i}" for i in reads)
        + "."
    )


def experiment(job):
    file, out, aligned = job
    sid = file.stem
    p = read(POOL / sid / "pool.pkl.gz")
    m = p["material"]
    rows = [
        x
        for x in map(json.loads, file.read_text().splitlines())
        if x["status"] == "located"
    ]
    shortlist = offer_order(p, rows, aligned)
    old = json.loads((ORDERS / sid / "rrf.json").read_text())
    ranked = select_material_portfolio(
        {
            "rrf": [
                dict(r, bytes=sum(material_bytes(m[r[k]]) for k in ("a", "b")))
                for r in old
            ],
            "field": shortlist,
        },
        budget=10,
    )
    folder = out / sid
    folder.mkdir()
    for name, order in [("fields", shortlist), ("mixed", ranked)]:
        relations = {}
        pairs = []
        for pos, row in enumerate(order, 1):
            assert pos == row["rank"]
            if "edited" in row:
                row["relation"] = guidance(row, pos, m)
            else:
                row["relation"] = re.sub(r"\bP\d+\.", f"P{pos}.", row["relation"])
            pairs.append(dict(rank=pos, A=m[row["a"]], B=m[row["b"]]))
            relations[str(pos)] = row["relation"]
        prompt = redact(uses(pairs, relations, inline_links=True))
        (folder / f"{name}.txt").write_text(prompt)
        (folder / f"{name}.json").write_text(
            json.dumps(order, ensure_ascii=False, indent=2)
        )
    return sid, len(shortlist), len(ranked), sum("edited" in r for r in ranked)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--aligned", action="store_true")
    args = parser.parse_args()
    args.out.mkdir()
    files = sorted(FIELDS.glob("S*.jsonl"))
    with ProcessPoolExecutor(max_workers=5) as pool:
        print(list(pool.map(experiment, [(f, args.out, args.aligned) for f in files])))
