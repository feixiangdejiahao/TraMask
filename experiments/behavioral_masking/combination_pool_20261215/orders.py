"""Label-free counterfactuals using the existing selectors and actual prompt projection."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from capture import BASE
from project import POOL, read

from eviweave.context_material import grounded_evidence
from eviweave.grounded_uses import uses
from eviweave.material_combinations import VALIDATION_USE
from eviweave.material_io import material_bytes, pair_identity
from eviweave.material_rank_fusion import (
    fuse_material_rankings,
    select_material_portfolio,
)
from eviweave.slice_behavior import read_behavior_graph
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def compare(job):
    path, out = job
    sid = path.name
    dest = out / sid
    dest.mkdir()
    metrics = json.loads((path / "metrics.json").read_text())
    assert metrics["same_choices"] and metrics["before"] == metrics["after"]
    selection = path / "selection"
    packages = read_behavior_graph(selection / "packages.json.gz")
    matches = read_behavior_graph(selection / "match_relations.json.gz")
    for file, data in [("packages", packages), ("match_relations", matches)]:
        assert (
            read_behavior_graph(BASE / sid / "selection" / f"{file}.json.gz") == data
        ), (sid, file)
    p = read(path / "pool.pkl.gz")
    by_id = {row["id"]: i for i, row in enumerate(p["material"])}
    final = json.loads((selection / "choices.json").read_text())
    current = {(row["A"], row["B"]): row for row in final}
    native = []
    for prior in p["prior"]:
        a, b = prior["A"], prior["B"]
        left, right = [p["material"][by_id[x]] for x in (a, b)]
        if (a, b) in current:
            row = current[a, b]
            assert row["origin"] == VALIDATION_USE
        else:
            ident = pair_identity(left, right)
            row = dict(
                A=a,
                B=b,
                bytes=material_bytes(left) + material_bytes(right),
                complete_identity=ident,
                origin=VALIDATION_USE,
            )
            packages[ident] = [left, right]
            matches[ident] = [
                dict(origin=VALIDATION_USE, relation=json.loads(json.dumps(prior)))
            ]
        native.append(dict(row, rank=prior["rank"]))
    orders = dict(final=final, native=native)
    sizes = {
        x["id"]: material_bytes(x)
        for x in p["material"]
        if x["id"] in {r[side] for r in final + native for side in "AB"}
    }
    orders["rrf"] = fuse_material_rankings(
        dict(orders), sizes, budget=10, reuse_supplement=False
    )
    orders["interleave"] = select_material_portfolio(
        dict(final=final, native=native), budget=10
    )
    # Keep both source ranks to audit losses, including replacements during closure.
    n = {(x["A"], x["B"]): x["rank"] for x in native}
    for k, rows in orders.items():
        assert len(rows) <= 10
        assert len({r["B"] for r in rows}) == len(rows)
        assert len({frozenset((r["A"], r["B"])) for r in rows}) == len(rows)
        output = grounded_evidence(
            p["issue"], rows, packages, matches, method="grounded_suite"
        )
        prompt = redact(uses(output["pairs"], output["relations"], inline_links=True))
        (dest / f"{k}.txt").write_text(prompt)
        order = []
        for rank, row in enumerate(rows, 1):
            a, b = row["A"], row["B"]
            key = (by_id[a], by_id[b])
            r = redact(output["relations"].get(str(rank), ""))
            assert not r or r in prompt
            order.append(
                dict(
                    rank=rank,
                    a=key[0],
                    b=key[1],
                    A=a,
                    B=b,
                    origin=matches[row["complete_identity"]][0]["origin"],
                    final=current[(a, b)]["rank"] if (a, b) in current else 0,
                    native=n.get((a, b), 0),
                    initial=p["initial"].index(key) + 1 if key in p["initial"] else 0,
                    added=key in p["new_links"],
                    relation=r,
                )
            )
        (dest / f"{k}.json").write_text(json.dumps(order, ensure_ascii=False, indent=2))
    # Distinct directed A+B offers with positive incremental coverage in at least one view.
    positive = set()
    for i in range(len(metrics["views"])):
        view = read(path / f"view{i}.pkl.gz")
        assert view["pairs"] == p["qualified"]
        positive.update(
            row["pair_index"] for row in view["candidates"] if row["b"] is not None
        )
        del view
    return dict(
        sid=sid,
        qualified=metrics["qualified"],
        positive=len(positive),
        before=metrics["before"],
        links=len(p["links"]),
        native=len(native),
        fresh=len(p["new_links"]),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    inputs = sorted(POOL.glob("S*"))
    assert len(inputs) == 36
    args.out.mkdir()
    with ProcessPoolExecutor(max_workers=5) as workers:
        summary = list(workers.map(compare, [(folder, args.out) for folder in inputs]))
    (args.out / "inventory.json").write_text(json.dumps(summary, indent=2))
