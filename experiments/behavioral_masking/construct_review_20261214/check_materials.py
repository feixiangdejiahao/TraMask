"""Recompute locations from the 93 original selected submissions, without reranking."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.context_material import _reuse_locations
from eviweave.slice_behavior import read_behavior_graph
from eviweave.usage_closure import usage_sites
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    cases,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.usage_closure_20261214.pilot import STUDY


def inspect(case):
    directory = Path(f"{STUDY}_full_r03") / case["model"] / case["trial"]
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    graph = read_behavior_graph(directory / "match_relations.json.gz")
    packages = read_behavior_graph(directory / "packages.json.gz")
    choices = read_json(directory / "choices.json")
    result = {
        "model": case["model"],
        "trial": case["trial"],
        "pairs": len(choices),
        "operations": 0,
        "uses": 0,
        "both": 0,
        "import_line": 0,
        "missing": "",
    }
    for pick in choices:
        identity = pick["complete_identity"]
        (match,) = graph[identity]
        if match["origin"] != "condition_coverage":
            continue
        rel = match["relation"]
        a, b = packages[identity]
        if "usage_basis" in rel:
            rel.pop("usage_sites", None)
            coords = usage_sites(a, b, rel)
            rel["usage_sites"] = coords
            result["uses"] += 1
            result["both"] += all(coords.values())
            for side, part in zip("AB", (a, b), strict=True):
                lines = part["text"].split("\n")
                if not coords[side]:
                    result["missing"] += f"P{pick['rank']}.{side} {rel['usage_basis']} "
                assert all(1 <= n <= len(lines) for n in coords[side])
                result["import_line"] += any(
                    lines[n - 1].lstrip().startswith(("import ", "from "))
                    for n in coords[side][:2]
                )
        else:
            pair = {"rank": pick["rank"], "A": a, "B": b}
            sites = {s: rel["operation_sites"][pick[s]]["sites"] for s in "AB"}
            loc = list(_reuse_locations(pair, rel, sites, issue))
            if loc:
                assert len(loc) == 3
                result["operations"] += 1
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    records = [inspect(case) for case in cases()]
    counts = {}
    for model in sorted({r["model"] for r in records}):
        summary = Counter()
        for r in records:
            if r["model"] == model:
                summary.update({k: v for k, v in r.items() if isinstance(v, int)})
                summary["submissions"] += 1
        counts[model] = summary
    args.out.mkdir(parents=True)
    save(args.out / "cases.tsv", records)
    write_json(args.out / "summary.json", counts)
