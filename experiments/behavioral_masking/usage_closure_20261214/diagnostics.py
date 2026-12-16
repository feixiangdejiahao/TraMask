"""Decompose support by the original directed graph, fragment pool and position."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.cited_examples import BUDGET, choose
from eviweave.condition_selection import add_donors
from eviweave.material_connection_search import material_roles
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    read,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.usage_closure_20261214.evaluate import index


def original_graph(t):
    d = read(Path(f"{ROOT}_domain_r02") / (t + ".json.gz"))
    programs = d["material"]
    links = d["qualified"]
    extra = read_json(Path(f"{ROOT}_inputs_r07") / (t + ".json"))
    add_donors(
        programs,
        [],
        links,
        set(d["eligible"]),
        extra,
        d["issue"],
        excluded=set(material_roles(programs)["excluded"]),
    )
    edges = {
        (programs[p["a"]]["id"], programs[p["b"]]["id"])
        for p in links
        if not p.get("returned_consumer_only")
    }
    edges.update((p["A"], p["B"]) for p in d["candidates"] if p["B"] is not None)
    return edges, {p["id"] for p in programs}


def diagnose(job):
    t, r, model, wanted, arms = job
    edges, stock = original_graph(t)
    selections = {}
    for name, base in arms.items():
        choices = read_json(base / model / t / "choices.json")
        selections[name] = [(p["A"], p["B"]) for p in choices]
    old = selections["prior"]
    current = selections["pool"]
    assert set(old) <= edges and len(old) <= len(current) <= 10, t
    assert all(a in stock and b in stock for a, b in current)
    # At the same position, veto only substitutions outside the original graph.
    fixed = []
    for j, pair in enumerate(current):
        if pair in edges:
            fixed.append(pair)
        elif j < len(old):
            fixed.append(old[j])
    assert (
        len({b for _, b in fixed}) == len(fixed) == len({frozenset(p) for p in fixed})
    )
    selections["fixed_edges"] = fixed
    info = {
        "trial": t,
        "model": r["model"],
        "group": r["group"],
        "edge_count": len(edges),
        "pool_substitutions": len(set(current) - set(old)),
        "out_of_graph": len(set(current) - edges),
        "missing_in_inventory": len(wanted - stock),
        "fixed_edges_pairs": len(fixed),
    }
    cutoff = {}
    for name, pairs in selections.items():
        first = {}
        for j, (a, b) in enumerate(pairs, 1):
            first.setdefault(a, j)
            first.setdefault(b, j)
        possible = bool(int(r["full"]) and wanted <= first.keys())
        if name != "fixed_edges":
            assert int(r[name]) == possible, (t, name)
        cutoff[name] = max(first[p] for p in wanted) if possible else 0
    info.update(cutoff)
    info["pair_alone"] = int(
        int(r["full"]) and any(wanted <= {a, b} for a, b in selections["full"])
    )
    return info


def budget_intervals(documents):
    """Sweep intact block packing at fixed ranking. Inclusion need not be monotone."""
    for trial, data in read_json(documents / "trials.json").items():
        if not data["selected"]:
            continue
        opened = {}
        for budget in range(1, BUDGET + 2):
            result = choose(data["candidates"], budget) if budget <= BUDGET else None
            selected = set(result[1]) if result else set()
            for span in sorted(opened.keys() - selected):
                yield {
                    "trial": trial,
                    "url": data["selected"]["url"],
                    "start": span[0],
                    "end": span[1],
                    "minimum": opened.pop(span),
                    "maximum": budget - 1,
                }
            for span in selected:
                opened.setdefault(span, budget)


def main(evaluation, out, documents):
    paths = read_json(evaluation / "summary.json")["arms"]
    arms = {
        "prior": Path(f"{ROOT}_final_r03"),
        **{k: Path(p) for k, p in paths.items()},
    }
    audits = index(arms["full"] / "audit.tsv")
    records = index(evaluation / "paired.tsv")
    identities = defaultdict(set)
    for r in rows(evaluation / "witnesses.tsv"):
        identities[r["trial"]].add(r["id"])
    jobs = [(t, r, audits[t]["model"], identities[t], arms) for t, r in records.items()]
    with ProcessPoolExecutor(10) as pool:
        data = list(pool.map(diagnose, jobs))
    curve = [
        {
            "k": k,
            **{
                key: sum(0 < r[key] <= k for r in data)
                for key in ("prior", "fixed_edges", "pool", "local", "full")
            },
        }
        for k in range(1, 11)
    ]
    out.mkdir()
    save(out / "trials.tsv", data)
    save(out / "prefix.tsv", curve)
    info = {
        k: sum(r[k] for r in data)
        for k in (
            "pool_substitutions",
            "out_of_graph",
            "pair_alone",
            "fixed_edges_pairs",
        )
    }
    write_json(out / "summary.json", info)
    if documents:
        save(out / "packing.tsv", list(budget_intervals(documents)))
    print(curve[-1], info)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("evaluation", type=Path)
    cli.add_argument("out", type=Path)
    cli.add_argument("--documents", type=Path)
    a = cli.parse_args()
    main(a.evaluation, a.out, a.documents)
