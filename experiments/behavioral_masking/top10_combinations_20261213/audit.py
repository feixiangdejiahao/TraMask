"""Compare the current hint text, historical scenes and cross-pair edits on the same ranks."""

import argparse
import re
from collections import Counter
from itertools import combinations, product
from math import comb
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.pair_contrasts import argument_contrasts, call_sites, cross_pair_contrasts
from eviweave.static_variations import _observations, variations
from eviweave.validation_use import context_differences
from experiments.behavioral_masking.construct_contrast_20261213.hints import block
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources
from experiments.behavioral_masking.upstream_alignment_20261213.compare import (
    BASE,
    TRACE,
    csv_rows,
)

REVIEW = Path("research/top10_combinations_20261213")
ORIGINAL = BASE / "20261213_upstream_alignment_r01"
SCENES = BASE / "20261119_validation_scenario_ranking_n88_r01"


def pair_rows(sid, pairs, hints, index):
    history = read_json(SCENES / "cases" / f"{sid}.json")["details"]
    for p, doc, choice, support, matches in sources(sid, pairs):
        r = index[sid, p]
        if choice["complete_identity"] != r["identity"]:
            raise ValueError((sid, p))
        old = history[r["identity"]]
        links = doc["code_connections"]
        shown = hints.get(str(p), [])
        if "input_scope" not in doc and shown != variations(links, support, matches):
            raise ValueError(f"{sid} P{p}: unaligned hints")
        direct = any(_observations(matches)) or any(
            x["relation"] == "same_receiver_operation_different_exits" for x in links
        )
        cells = [
            cell
            for s in support
            for cell in s["new_relations"]
            if cell["atom"][0] == "context_pair"
        ]
        yield {
            "case": sid,
            "rank": p,
            "identity": r["identity"],
            "support": r["support"],
            "scenes": old["scenes"],
            "novel": old["scenes"] - old["already_expressed"],
            "context_cells": len(cells),
            "contexts": len(context_differences(support)),
            "hints": len(shown),
            "specific": int(direct and bool(shown)),
        }


def stages(pairs):
    sites, _, _ = call_sites(pairs)
    shared, linked = set(), set()
    for uses in sites.values():
        ranks = {rank for group in uses.values() for rank in group}
        shared.update(combinations(sorted(ranks), 2))
    for _, _, _, left, right in argument_contrasts(sites):
        linked.update(tuple(sorted(ij)) for ij in product(left, right))
    return shared, linked


def audit(run, out):
    out.mkdir(parents=True)
    index = {
        (r["case"], int(r["rank"])): r
        for r in read_rows(ORIGINAL / "pairs.tsv")
        if r["delivered"] == "1"
    }
    inventory = read_json(run / "inventory.json")
    pairs, cases, graphs = [], [], {}
    for d in sorted(TRACE.iterdir()):
        sid = d.name
        e = read_json(d / "evidence.json")
        if (
            e["hints"]
            and block(e["hints"])
            not in read_json(d / "trace/request.json")["messages"][1]["content"]
        ):
            raise ValueError(f"{sid} hints absent")
        pairs.extend(pair_rows(sid, e["pairs"], e["hints"], index))
        v = inventory[sid]
        actual = cross_pair_contrasts(e["pairs"])
        if dict(delivered=len(e["pairs"]), **actual) != v:
            raise ValueError(f"{sid} changed menu")
        fragments = [{(p[k]["path"], p[k]["text"]) for k in "AB"} for p in e["pairs"]]
        shared = sum(bool(a & b) for a, b in combinations(fragments, 2))
        graphs[sid] = stages(e["pairs"])
        if len(graphs[sid][1]) != v["linked_pairs"]:
            raise ValueError(f"{sid} argument coverage")
        cases.append(
            {
                "case": sid,
                "pairs": v["delivered"],
                "fragments": v["fragments"],
                "all_edges": comb(v["delivered"], 2),
                "shared_fragment": shared,
                "same_callee": len(graphs[sid][0]),
                "linked": v["linked_pairs"],
                "argument_diffs": v["contrasts"],
                "selected": len(v["choices"]),
                "issues": len(v["issues"]),
            }
        )
    if set(index) != {(r["case"], r["rank"]) for r in pairs}:
        raise ValueError("unmatched deliveries")
    table(out / "pairs.tsv", pairs)
    table(out / "cases.tsv", cases)
    summary = {
        "inventory": {k: sum(c[k] for c in cases) for k in cases[0] if k != "case"}
    }
    for col in ["scenes", "novel", "context_cells", "contexts", "hints", "specific"]:
        selected = [p for p in pairs if p[col]]
        confirmed = [p for p in selected if p["support"]]
        summary[col] = {
            "count": sum(p[col] for p in selected),
            "pairs": len(selected),
            "cases": len({p["case"] for p in selected}),
            "support_pairs": len(confirmed),
            "support_count": sum(p[col] for p in confirmed),
            "families": len({k for p in confirmed for k in p["support"].split()}),
        }
    old = {(r["case"], r["family"]): r for r in csv_rows(SCENES / "per_gap.csv")}
    labels = {r["family"]: r for r in read_rows(REVIEW / "assessment.tsv")}
    rows = []
    for g in read_rows(ORIGINAL / "families.tsv"):
        sid, key = g["case"], g["family"]
        r = labels.pop(key)
        choices = inventory[sid]["choices"]
        ends = set(r["bridge"].split("+"))
        nums = {int(m) for m in re.findall(r"P(\d+)", r["bridge"])}
        rank_match = [
            str(i) for i, c in enumerate(choices, 1) if set(c["ranks"]) == nums
        ]
        side_match = [
            str(i)
            for i, c in enumerate(choices, 1)
            if {c[k].split("@")[0] for k in ("left", "right")} <= ends
        ]
        prev = old[sid, key]
        rows.append(
            dict(
                case=sid,
                **r,
                title=g["title"],
                classification=g["classification"],
                support=g["matched_ranks"],
                same_callee=int(tuple(sorted(nums)) in graphs[sid][0]),
                linked=int(tuple(sorted(nums)) in graphs[sid][1]),
                menu_rank=" ".join(rank_match),
                menu_side=" ".join(side_match),
                **{k: prev[k] for k in ("current", "assembled_all", "assembled_novel")},
            )
        )
    if labels:
        raise ValueError(labels)
    table(out / "families.tsv", rows)
    for col in ["current", "assembled_all", "assembled_novel"]:
        summary[col] = {
            k: sum(bool(g[col]) and int(g[col]) <= k for g in rows) for k in (1, 5, 10)
        }
    for col in ["level", "role", "scope"]:
        summary[col] = dict(Counter(r[col] for r in rows))
    for col in ["menu_rank", "menu_side"]:
        summary[col] = [g["family"] for g in rows if g[col]]
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    audit(args.run, args.out)
