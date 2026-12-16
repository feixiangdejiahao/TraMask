"""Validate each request pair and bind the recorded judgments to per-call rows."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.upstream_alignment_20261213.attachments import (
    variants,
)

REVIEW = Path("research/upstream_alignment_20261213")


def collect(run):
    jobs = read_rows(run / "requests.tsv")
    protocol = read_json(run / "protocol.json")
    expected = {
        (str(i), sid, arm)
        for sid in protocol["cases"]
        for i in range(1, 1 + protocol["repetitions"])
        for arm in ("body", "parts")
    }
    calls = []
    by_call = {}
    for r in jobs:
        key = r["repeat"], r["case"], r["arm"]
        expected.remove(key)
        folder = run.joinpath(*key)
        original, views = variants(Path(protocol["source"]) / "plan/cases" / r["case"])
        original["messages"][1]["content"] = views[r["arm"]]
        if read_json(folder / "request.json") != original:
            raise ValueError(f"{folder}: not the paired input")
        uses = [] if r["error"] else read_json(folder / "parsed.json")["uses"]
        by_call[key] = uses
        u = read_json(folder / "usage.json")["usage"]
        calls.append(
            {
                **r,
                "n": len(uses),
                "prompt": u["prompt_tokens"],
                "tokens": u["total_tokens"],
                "seconds": read_json(folder / "http.json")["seconds"],
            }
        )
    if expected:
        raise ValueError(expected)
    rows = []
    targets = {
        (x["repeat"], x["case"], x["arm"], g)
        for x in calls
        for g in {
            "S070": ["G3"],
            "S071": ["G1", "G2", "G3"],
            "S072": ["G1"],
            "S085": ["G1"],
        }.get(x["case"], [])
    }
    for path in ("s071.tsv", "superjson_shards.tsv"):
        for r in read_rows(REVIEW / path):
            key = r["repeat"], r["case"], r["arm"]
            targets.remove((*key, r["gap"]))
            ids = [int(i) for i in r["rows"].split()]
            if any(not 1 <= i <= len(by_call[key]) for i in ids):
                raise ValueError((key, ids))
            citations = [str(by_call[key][i - 1]["pair"]) for i in ids]
            rows.append({**r, "complete": int(bool(ids)), "p": " ".join(citations)})
    if targets:
        raise ValueError(targets)
    return calls, sorted(
        rows, key=lambda r: (r["repeat"], r["case"], r["gap"], r["arm"])
    )


def report(run, out):
    calls, rows = collect(run)
    out.mkdir(parents=True)
    table(out / "trials.tsv", calls)
    table(out / "judgments.tsv", rows)
    summary = {}
    for arm in ("body", "parts"):
        selected = [c for c in calls if c["arm"] == arm]
        judgments = [r for r in rows if r["arm"] == arm]
        hits = Counter(r["repeat"] for r in judgments if r["complete"])
        summary[arm] = {
            "calls": len(selected),
            "denominator": len(judgments),
            "complete": sum(hits.values()),
            "rounds": [hits[i] for i in ("1", "2", "3")],
            "errors": sum(bool(c["error"]) for c in selected),
            **{
                k: sum(c[k] for c in selected)
                for k in ("n", "prompt", "tokens", "seconds")
            },
        }
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    report(args.run, args.out)
