"""Recover definition chains and observation roles behind the archived short edges."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources


def inspect(run):
    for folder in sorted((run / "plan/cases").iterdir()):
        e = read_json(folder / "evidence.json")
        for p, doc, _, supports, _ in sources(folder.name, e["pairs"]):
            edges = [
                c
                for c in doc["code_connections"]
                if c["relation"] == "imported_call_to_source_declaration"
            ]
            for edge in edges:
                links = [
                    r
                    for support in supports
                    for r in support["external_relations"]
                    if r["atom"][0] == "source_definition"
                    and r["target"] == edge["target"]
                    and r["port"] == edge["slot"]
                    and r["receipt"]["api"] == edge["api"]
                    and r["receipt"]["call_range"] == edge["A_call"]["bytes"]
                    and r["receipt"]["definition_range"]
                    == edge["B_declaration"]["bytes"]
                ]
                if not links:
                    raise ValueError((folder.name, p, edge))
                routes = {
                    tuple(a["api"] for a in r["receipt"]["definition_path"])
                    for r in links
                }
                (route,) = routes
                anchors = [a for r in links for a in r["root_association"]["anchors"]]
                text = f"{edge['target']}.{edge['slot']} in A: see {edge['api']} in B."
                yield {
                    "case": folder.name,
                    "p": p,
                    "depth": len(route),
                    "route": " -> ".join(route),
                    "B": doc["B"]["name"],
                    "A_range": edge["A_call"]["bytes"],
                    "B_range": edge["B_declaration"]["bytes"],
                    "association": " ".join(sorted({a["basis"] for a in anchors})),
                    "observation": " ".join(
                        sorted(
                            {
                                a["observation"]["kind"]
                                for a in anchors
                                if "observation" in a
                            }
                        )
                    ),
                    "rendered": int(text in e["hints"][str(p)]),
                    "hint": text,
                }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(inspect(args.run))
    args.out.mkdir(parents=True)
    table(args.out / "paths.tsv", rows)
