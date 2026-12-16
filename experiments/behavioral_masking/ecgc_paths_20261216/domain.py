"""Recompute production paths before looking at the corresponding frozen Top10."""

import argparse
import gzip
import pickle
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.blobs import BlobStore
from eviweave.combination_guidance import program_workspace
from eviweave.consumer_context import interface_sources
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data

ROOT = Path("results/behavioral_masking")
PREFIX = "20261215_ecgc_completion_"
CATALOG = ROOT / (PREFIX + "catalog_r01")


def inputs(sid, external):
    if external:
        with gzip.open(CATALOG / sid / "catalog.pkl.gz", "rb") as f:
            ws, programs, sites, prior, issue, sources = pickle.load(f)
        manifest = None
        obs = {}
    else:
        pool, ws, _, _, manifest, obs = data(FLOW, sid)
        programs, sites, prior, issue = (
            pool[k] for k in ("material", "sites", "prior", "issue")
        )
        sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
    ws = program_workspace(ws, programs, sites)
    return (ws, programs, sites, prior, issue, list(sources)), manifest, obs


def measure(job, *, load_inputs=inputs):
    from eviweave.callback_types import CallbackCheck

    sid, external, target, answers = job
    out = target / sid
    started = monotonic()
    args, manifest, obs = load_inputs(sid, external)
    ws = args[0]
    checks = CallbackCheck(manifest)

    def prepare(system, text):
        save(out / "question.json", {"system": system, "text": text})

    def bind(system, text):
        prepare(system, text)
        d = answers / sid
        q = read(d / "request.json")
        assert [m["content"] for m in q["messages"]] == [system, text]
        return read(d / "parsed.json")

    issues, study = [], {}
    choices = select(
        *args,
        observed=obs,
        issues=issues,
        study=study,
        prepare=prepare if answers is None else None,
        ask=bind if answers is not None else None,
        callback_check=checks,
    )
    assert [c["rank"] for c in choices] == list(range(1, len(choices) + 1)) and len(
        choices
    ) <= 10
    result = {
        "external": external,
        "seconds": round(monotonic() - started, 3),
        "n": len(choices),
        "candidates": study["raw"],
        "unique": len(study["program"]),
        "callback_checks": len(checks.records),
        "unresolved": len(issues),
        "question": (out / "question.json").exists(),
    }
    save(out / "checks.json", checks.records)
    save(out / "issues.json", issues)
    save(out / "choices.json", choices)
    save(out / "uses.json", ws["uses"])
    save(out / "program.json", study["program"])
    save(out / "origins.json", Counter(study["origins"]))
    save(out / "stats.json", result)
    print(sid, result["n"], result["question"], result["seconds"], flush=True)
    return sid, result


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--answers", type=Path)
    p.add_argument("--only", nargs="+")
    p.add_argument("--workers", type=int, default=5)
    opts = p.parse_args()
    opts.out.mkdir()
    dev = read(FLOW / "inputs.json")["cases"]
    ext = read(CATALOG / "times.json")
    keys = opts.only or [*dev, *ext]
    assert set(keys) <= set(dev) | set(ext) and len(keys) == len(set(keys))
    with ProcessPoolExecutor(opts.workers) as workers:
        results = dict(
            workers.map(measure, [(k, k in ext, opts.out, opts.answers) for k in keys])
        )
    save(opts.out / "summary.json", results)


if __name__ == "__main__":
    main()
