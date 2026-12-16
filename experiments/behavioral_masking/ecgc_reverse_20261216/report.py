"""Compare two frozen selection panels. Match prior judgements only after selection."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from eviweave.path_selection import _experiment, _source
from eviweave.path_trace import trace_requirements
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import signature

BASE = Path("results/behavioral_masking/20261216_ecgc_contrast_panel_r09")
LABELS = BASE.parent / "20261216_ecgc_entry_audit_r01/known.tsv"


def main(panel, dest, replica):
    dest.mkdir()
    old = read_json(BASE / "summary.json")
    data = read_json(panel / "summary.json")
    assert data.keys() == old.keys()
    known = defaultdict(list)
    for row in read_rows(LABELS):
        known[row["key"]].append(int(row["rank"]))
    totals = defaultdict(Counter)
    seconds = defaultdict(list)
    detail = []
    labels = []
    for key, stats in sorted(data.items()):
        if replica:
            for name in [
                "program",
                "choices",
                "issues",
                "uses",
                "checks",
                "question",
                "origins",
            ]:
                f = panel / key / (name + ".json")
                b = replica / key / f.name
                assert (
                    not f.exists() and not b.exists()
                ) or f.read_bytes() == b.read_bytes(), (key, name)
        before = read_json(BASE / key / "choices.json")
        selected = read_json(panel / key / "choices.json")
        pool = read_json(panel / key / "program.json")
        keys = {signature(c): c["rank"] for c in selected}
        # The unranked pool lacks the fixture prelude added at selection.
        # Check actual membership using the normalized intervention key.
        offered = {_experiment(c) for c in pool}
        assert all(_experiment(c) in offered for c in selected)
        assert len(selected) <= 10
        for group in (pool, selected):
            assert len({_experiment(c) for c in group}) == len(group)
            for r in group:
                sources = [_source(r), *r.get("other_sources", ())]
                assert len(sources) == len(
                    {json.dumps(v, sort_keys=True) for v in sources}
                ), key
                joint = r["joint"]
                assert joint["basis"] == "source" and joint["read"]
                assert (
                    joint["change"][0] in joint["calls"]
                    and joint["consumer"] in joint["calls"]
                )
        split = "external" if stats["external"] else "dev"
        hits = []
        for rank in known[key]:
            orig = before[rank - 1]
            place = keys.get(signature(orig))
            hits.append(place)
            after = selected[place - 1] if place else None
            labels.append(
                {
                    "key": key,
                    "before": rank,
                    "after": place,
                    "retained": int(place is not None),
                    "consumer_unchanged": bool(after)
                    and (
                        after["path"]["decision"]["consumed_at"]
                        == orig["path"]["decision"]["consumed_at"]
                    ),
                    "requirements": sorted(trace_requirements(after["path"]))
                    if after
                    else [],
                    "sources": 1 + len(after.get("other_sources", ())) if after else 0,
                }
            )
        obligations = [trace_requirements(r["path"]) for r in selected]
        row = {
            **{
                name: sum(name in required for required in obligations)
                for name in (
                    "operand",
                    "result_read",
                    "result_fields",
                    "whole_result",
                    "exit_fields",
                )
            },
            "previous_empty": int(not before),
            "added": sum(
                signature(r) not in {signature(q) for q in before} for r in selected
            ),
            "multi_source": sum(bool(r.get("other_sources")) for r in selected),
            "raw": stats["candidates"],
            "pool": len(pool),
            "top": len(selected),
            "empty": int(not selected),
            "previous": len(before),
            "kept": sum(signature(r) in keys for r in before),
            "previous_known": int(bool(known[key])),
            "retained": int(any(hits)),
            "retained_ranks": sum(bool(x) for x in hits),
            "implicit": sum(
                "event" in (kind for _, kind in r["joint"]["edges"])
                or r["joint"]["read_owner"] != r["host"]
                or "creation_order" in r["path"]["requirements"]
                for r in selected
            ),
        }
        totals[split].update(row)
        detail.append(dict(key=key, split=split, **row))
        seconds[split].append(stats["seconds"])
    for group in totals:
        totals[group]["median_seconds"] = median(seconds[group])
    save(dest / "cases.tsv", detail)
    save(dest / "known.tsv", labels)
    write_json(dest / "summary.json", dict(totals))
    print(dict(totals))
    print([r for r in labels if not r["after"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--replica", type=Path)
    main(**vars(parser.parse_args()))
