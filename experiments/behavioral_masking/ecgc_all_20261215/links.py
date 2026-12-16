"""What part of the earlier pair evidence is visible in the delivered comparison?"""

import argparse
import gzip
import pickle
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.report import rows, table


def inspect(row):
    with gzip.open(Path(row["panel"]) / "inputs.pkl.gz") as f:
        ws, _, _, prior, _, _ = pickle.load(f)
    uses = {p["label"]: p["id"] for p in ws["uses"] if not p["label"].startswith("D")}
    edges = {(p["A"], p["B"]) for p in prior}
    for c in read_json(Path(row["ranking"]) / "choices.json"):
        if "invalid" in c:
            continue
        path = c["path"]
        host, donor = uses[c["host"]], uses.get(c["donor"])
        yield {
            "key": row["key"],
            "model": row["model"],
            "rank": c["rank"],
            "host": c["host"],
            "donor": c["donor"],
            "origin": path["origin"],
            "prior_pair": (host, donor) in edges,
            "either_order": (host, donor) in edges or (donor, host) in edges,
            "both_calls": path["at"]["call"] is not None
            and path["from_use"]["call"] is not None,
            "recorded_link": bool(path["links"]),
            "clear": row["criterion_status"] == "clear",
            "hit": row["grade"] == "E" and c["rank"] == int(row["rank"]),
        }


def summary(group):
    return {
        "n": len(group),
        "source": Counter(r["origin"] for r in group),
        "donor": Counter(r["donor"][0] for r in group),
        **{
            name: sum(r[name] for r in group)
            for name in [
                "prior_pair",
                "either_order",
                "both_calls",
                "recorded_link",
                "hit",
            ]
        },
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("table", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    result = [v for r in rows(a.table) if r["status"] == "ranked" for v in inspect(r)]
    a.out.mkdir()
    table(a.out / "links.tsv", result)
    groups = {
        "full": result,
        "semantic_and_combined": [r for r in result if r["origin"] != "program"],
        "clear": [r for r in result if r["clear"]],
        "hits": [r for r in result if r["hit"]],
    }
    write_json(
        a.out / "summary.json", {name: summary(group) for name, group in groups.items()}
    )
