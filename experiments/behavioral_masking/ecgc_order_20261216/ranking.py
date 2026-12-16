"""Locate the raw and actual selection ranks separately, with a coarse grouping control."""

import gzip
import json
import pickle
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import program_workspace
from eviweave.consumer_context import interface_sources
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data


def measure(job):
    sid, reference, catalog = job
    if catalog:
        with gzip.open(catalog / sid / "catalog.pkl.gz", "rb") as stream:
            ws, programs, sites, prior, issue, sources = pickle.load(stream)
        observed = {}
        stage = "expanded"
    else:
        pool, ws, _, _, manifest, observed = data(FLOW, sid)
        programs, sites = pool["material"], pool["sites"]
        prior, issue = pool["prior"], pool["issue"]
        sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
        stage = "choices"
    workspace = program_workspace(ws, programs, sites)
    study = {}
    issues = []
    chosen = select(
        workspace,
        programs,
        sites,
        prior,
        issue,
        sources,
        observed=observed,
        issues=issues,
        study=study,
    )
    views = read_json(reference / sid / f"{stage}.json")

    assert json.loads(json.dumps(chosen)) == views
    # Extend the grouped order for diagnostic positions only. Never send >10.
    counts = Counter()
    end_counts = Counter()
    rows = []
    for raw, item in enumerate(study["program"], 1):
        decision = item["path"]["decision"]
        key = (
            decision["setup"],
            decision["operation"],
            decision["input"],
            tuple(decision["through"]),
            decision["exit"],
        )
        end = (decision["operation"], tuple(decision["through"][-1:]), decision["exit"])
        rows.append(
            {
                "raw": raw,
                "host": item["host"],
                "donor": item["donor"],
                "decision": decision,
                "pass_index": counts[key],
                "coarse_pass": end_counts[end],
                "change": item["variant"],
            }
        )
        counts[key] += 1
        end_counts[end] += 1
    for name, group in (("position", "pass_index"), ("coarse_position", "coarse_pass")):
        for position, row in enumerate(sorted(rows, key=lambda x: x[group]), 1):
            row[name] = position
    first = sorted(rows, key=lambda r: r["position"])[:10]
    assert len(first) == len(chosen)
    for row, sel in zip(first, chosen):
        item = study["program"][row["raw"] - 1]
        assert item["path"] == sel["path"]
    return sid, {"rows": rows, "issues": issues}


def main(reference, out, catalog=None):
    out.mkdir()
    with ProcessPoolExecutor(5) as workers:
        stats = dict(
            workers.map(
                measure,
                [
                    (sid, reference, catalog)
                    for sid in read_json(reference / "summary.json")
                ],
            )
        )
    write_json(out / "positions.json", stats)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
