"""Recompute the source projection on both frozen domains, without inference."""

import argparse
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.field_lifetimes import lifetime_paths, replacement_paths
from eviweave.reentry_contrast import reentry_case, reentry_request
from experiments.behavioral_masking.ecgc_paths_20261216.domain import (
    CATALOG,
    FLOW,
    PREFIX,
    ROOT,
    inputs,
)


def analyze(job):
    key, external, previous, out = job
    (workspace, programs, sites, prior, issue, sources), _, observed = inputs(
        key, external
    )
    original, diagnostics = replacement_paths(workspace["uses"], sources)
    assert previous == {"paths": original, "issues": diagnostics}, key
    paths, issues = lifetime_paths(workspace["uses"], sources)
    binding = None
    if paths:
        index = Uses(workspace, programs, sites, prior, issue, observed)
        case = reentry_case(index, issue, paths)
        request = reentry_request(case, paths)
        if request:
            write_json(out / key / "case.json", case)
            write_json(out / key / "request.json", request)
            binding = {
                "host": index.labels[case["a"]],
                "donor": index.labels[case["b"]],
            }
        else:
            issues.append({"reason": "no public callback pair for these source paths"})
    return key, {
        "external": external,
        "previous": len(original),
        "paths": paths,
        "issues": issues,
        "binding": binding,
    }


def summary(records):
    return {
        "deliveries": len(records),
        "old_triples": sum(r["previous"] for r in records),
        "deliveries_with_paths": sum(bool(r["paths"]) for r in records),
        "paths": sum(len(r["paths"]) for r in records),
        "events": dict(Counter(p["event"] for r in records for p in r["paths"])),
        "questions": sum(bool(r["binding"]) for r in records),
        "issues": dict(Counter(i["reason"] for r in records for i in r["issues"])),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    old = read_json(ROOT / (PREFIX + "lifetimes_r02") / "cohort.json")
    dev = read_json(FLOW / "inputs.json")["cases"]
    ext = read_json(CATALOG / "times.json")
    assert len(dev) == 36 and len(ext) == 110 and set(old) == set(dev) | set(ext)
    jobs = [(key, key in ext, old[key], args.out) for key in [*dev, *ext]]
    args.out.mkdir()
    with ProcessPoolExecutor(args.workers) as workers:
        cohort = dict(workers.map(analyze, jobs))
    stats = {
        name: summary([cohort[k] for k in keys])
        for name, keys in (("dev", dev), ("external", ext))
    }
    write_json(args.out / "cohort.json", cohort)
    write_json(args.out / "summary.json", stats)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
