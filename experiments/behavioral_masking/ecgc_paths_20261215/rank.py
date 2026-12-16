"""Project the same preselection pool. Never consume labels or scored outputs."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from experiments.behavioral_masking.combination_pool_20261215.project import (
    read as load,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import ACCEPTANCE, message


def run(job):
    sid, folder, panel, observed, out, draft, manifest, requests = job
    pool = load(Path(folder) / "pool.pkl.gz")
    ws = read(panel / sid / "workspace.json")
    if requests:
        messages = read(requests / sid / "request.json")["messages"]
        assert messages[0]["content"] == ACCEPTANCE, sid
        assert messages[1]["content"] == redact(message(pool["issue"], ws)), sid
    programs = pool["material"]
    observations = {}
    if observed:
        for key, uid in read(observed / sid / "ids.json").items():
            assert programs[int(key)]["id"] == uid
        observations = {
            int(k): v for k, v in read(observed / sid / "observed.json").items()
        }
    sources = interface_sources(programs, BlobStore(manifest.parent / "blobs"))
    issues = []
    study = {}
    first = (lambda: read(draft / sid / "choices.json")) if draft else None
    ranked = select(
        ws,
        programs,
        pool["sites"],
        pool["prior"],
        pool["issue"],
        sources,
        first,
        issues=issues,
        observed=observations,
        study=study,
    )
    write(out / sid / "choices.json", ranked)
    write(out / sid / "search.json", dict(study, issues=issues))
    return sid, {
        "choices": len(ranked),
        "bindings": study["bindings"],
        "raw": study["raw"],
        "distinct": len(study["program"]),
        "static": sum(r.get("path", {}).get("origin") == "program" for r in ranked),
        "combined": sum(r.get("path", {}).get("origin") == "combined" for r in ranked),
        "issues": len(issues),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("panel", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--observed", type=Path)
    sources = p.add_mutually_exclusive_group()
    sources.add_argument("--static-only", action="store_true")
    sources.add_argument(
        "--requests",
        nargs=2,
        type=Path,
        metavar=("SOURCE", "MAPPING"),
        help="Archived requests and the locations of completed proposals",
    )
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--cases", nargs="+")
    a = p.parse_args()
    a.out.mkdir()
    cfg = read(a.panel / "batch.json")
    folders = read(a.panel / "sources.json")
    if a.requests:
        batch, mapping = a.requests
        drafts = {sid: Path(path) for sid, path in read(mapping).items()}
    else:
        batch = None
        drafts = {sid: None if a.static_only else Path(cfg["fixed"]) for sid in folders}
    jobs = [
        (
            sid,
            folders[sid],
            a.panel,
            a.observed,
            a.out,
            draft,
            Path(read(Path(cfg["manifests"]) / sid / "timings.json")["manifest"]),
            batch,
        )
        for sid, draft in drafts.items()
        if not a.cases or sid in a.cases
    ]
    result = {}
    with ProcessPoolExecutor(a.workers) as workers:
        for sid, row in workers.map(run, jobs):
            result[sid] = row
            print(sid, list(row.values()), flush=True)
    write(a.out / "summary.json", result)


if __name__ == "__main__":
    main()
