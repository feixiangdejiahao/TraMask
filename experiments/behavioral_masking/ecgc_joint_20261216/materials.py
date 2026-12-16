"""Rebuild the joint material panel from delivery snapshots without reading previous selections."""

import argparse
import gzip
import pickle
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import manifest_panel, program_workspace
from eviweave.consumer_context import interface_sources
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    SNAPS,
    TRIALS,
    catalog,
)
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW

ROOT = Path("results/behavioral_masking")
PANEL = ROOT / "20261216_ecgc_joint_material_r02"


def inputs(sid, external, root=PANEL):
    """Return exactly the tuple expected by ecgc_paths_20261216.domain."""
    with gzip.open(root / sid / "catalog.pkl.gz", "rb") as stream:
        args, manifest, obs = pickle.load(stream)
    assert (manifest is None) == external
    return args, manifest, obs


def build(sid, raw, output):
    started = monotonic()
    out = output / sid
    if isinstance(raw, Path):
        out.mkdir()
        manifest = raw
        issue, base, sites, programs, prior, obs, unresolved = manifest_panel(manifest)
        sources = list(
            interface_sources(programs, BlobStore(manifest.parent / "blobs"))
        )
    else:
        case, trial, snap = raw
        key, _, discovery, issues, _, _, full = catalog(case, trial, snap, output)
        assert key == sid
        base, programs, sites, prior, issue, sources = full
        manifest, obs = None, {}
        unresolved = {
            "interfaces": issues,
            **{
                k: discovery[k]
                for k in (
                    "discovery_issues",
                    "agent_unresolved",
                    "repository_unresolved",
                )
            },
        }
    ws = program_workspace(base, programs, sites)
    args = ws, programs, sites, prior, issue, sources
    stats = {
        "external": manifest is None,
        "programs": len(programs),
        "prior": len(prior),
        "hosts": len(ws["indices"]),
        "neighbors": len(ws["neighbors"]),
        "base_hosts": len(base["indices"]),
        "uses": len(ws["uses"]),
        "seconds": round(monotonic() - started, 3),
    }
    save(out / "stats.json", stats)
    save(out / "issues.json", unresolved)
    temp = out / "catalog.tmp"
    with gzip.open(temp, "wb", compresslevel=1) as stream:
        pickle.dump((args, manifest, obs), stream)
    temp.rename(out / "catalog.pkl.gz")
    return stats


def jobs():
    # Only cohort membership and cost are read from archived runs.
    cohort = read(ROOT / "20261216_ecgc_paths_domain_r06" / "summary.json")
    times = read(ROOT / "20261215_ecgc_completion_catalog_r01" / "times.json")
    batch = Path(
        read(Path(read(FLOW / "inputs.json")["panel"]) / "batch.json")["manifests"]
    )
    dev = {
        k: Path(read(batch / k / "timings.json")["manifest"])
        for k, row in cohort.items()
        if not row["external"]
    }
    assert (
        len(dev) == 36
        and len(times) == 110
        and (dev.keys() | times.keys()) == cohort.keys()
    )
    yield from dev.items()
    records = deliveries()
    existing = {c["trial"] for c in read(TRIALS / "trials.json")}
    snapshots = {f.name: f for d in SNAPS for f in d.glob("*.json.gz")}
    for sid in sorted(times, key=times.get, reverse=True):
        case = records[sid]
        name = case["trial"] + ".json.gz"
        if case["trial"] in existing:
            trial, snap = TRIALS / case["model"] / name, snapshots[name]
        else:
            trial = ROOT / "20261215_ecgc_all_inputs_r01" / case["model"] / name
            snap = ROOT / "20261215_ecgc_all_snapshot_r01" / name
        yield sid, (case, trial, snap)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--first", nargs="+", default=[])
    args = parser.parse_args()
    args.output.mkdir()
    rows = dict(jobs())
    order = dict.fromkeys([*args.first, *rows])
    with ProcessPoolExecutor(args.workers) as pool:
        live = {
            pool.submit(build, sid, rows[sid], args.output): sid
            for sid in order
            if args.only is None or sid in args.only
        }
        summaries = {}
        for result in as_completed(live):
            sid = live[result]
            summaries[sid] = result.result()
            print(len(summaries), sid, summaries[sid]["seconds"], flush=True)
    save(args.output / "summary.json", dict(sorted(summaries.items())))


if __name__ == "__main__":
    main()
