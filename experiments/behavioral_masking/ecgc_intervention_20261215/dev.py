"""Freeze program-only decisions and replay already completed proposals without inference."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.observation_frontier import delegation, frontier, rendered_reads
from eviweave.script_observations import script_observations
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.observation_gaps import (
    SELECT,
    selection_input,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import bind
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data

ROOT = Path("results/behavioral_masking")
FLOW = ROOT / "20261215_ecgc_flow_input_r01"


def check(job):
    sid, out = job
    pool, ws, idx, _, manifest, obs = data(FLOW, sid)
    sources = tuple(
        interface_sources(pool["material"], BlobStore(manifest.parent / "blobs"))
    )
    runs = script_observations(manifest, obs, idx.programs, indices=ws["indices"])
    rows = frontier(idx, rendered_reads(idx, runs))
    c = Counter(
        rows=len(rows),
        labelled=sum("[labelled" in row for row in rows),
        varies=sum("varies]" in row for row in rows),
        guards=sum("[if " in s for s in delegation(idx)),
        observations=sum(
            len(r["observations"]) for history in runs.values() for r in history
        ),
    )

    def run(ideas=None, review=None, observed=obs):
        issues = []
        return select(
            ws,
            pool["material"],
            pool["sites"],
            pool["prior"],
            pool["issue"],
            sources,
            ideas,
            review=review,
            issues=issues,
            observed=observed,
        )

    def capture(index, bindings, offers):
        prompt = selection_input(pool["issue"], ws, index, bindings, runs, offers)
        save(out / sid / "request.json", dict(system=SELECT, prompt=redact(prompt)))
        return {"selected": [{"choose": f"G{i}"} for i in range(1, len(offers) + 1)]}

    chosen = run(review=capture)
    save(out / sid / "choices.json", chosen)
    save(out / sid / "no_receipts.json", run(observed={}))
    c.update(choices=len(chosen), nonempty=int(bool(chosen)))
    old = ROOT / "20261215_ecgc_semantic_r03" / sid / "parsed.json"
    if old.exists():
        original = {
            r["label"]: r["text"]
            for r in read(ROOT / "20261215_ecgc_panel_r07" / sid / "workspace.json")[
                "uses"
            ]
        }
        now = {r["label"]: r["text"] for r in ws["uses"]}
        retained = [
            r
            for r in read(old)["selected"]
            if all(
                r[k] in now and original.get(r[k]) == now[r[k]]
                for k in ["host", "donor"]
            )
        ]
        mixed = run(lambda: bind(ws, {"selected": retained}))
        save(out / sid / "mixed.json", mixed)
        c.update(
            frozen=len(retained),
            mixed_semantic=sum(
                r["path"]["origin"] == "semantic" for r in mixed if "invalid" not in r
            ),
        )
    for name in ("contract", "transfer"):
        parsed = ROOT / f"20261215_ecgc_flow_{name}_r01" / sid / "parsed.json"
        if parsed.exists():
            original = read(FLOW / sid / "workspace.json")
            assert [(r["label"], r["text"]) for r in original["uses"]] == [
                (r["label"], r["text"]) for r in ws["uses"]
            ]
            frozen = run(review=lambda *args: read(parsed))
            save(out / sid / f"{name}.json", frozen)
            c.update(
                citations=len(frozen), located=sum("invalid" not in r for r in frozen)
            )
    return sid, c


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir()
    with ProcessPoolExecutor(8) as jobs:
        summary = dict(
            jobs.map(check, [(sid, out) for sid in read(FLOW / "inputs.json")["cases"]])
        )
    save(out / "summary.json", summary)
    print(sum(summary.values(), Counter()))
