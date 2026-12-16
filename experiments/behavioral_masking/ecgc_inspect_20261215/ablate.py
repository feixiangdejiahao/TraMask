"""Hold evidence and proposal generation fixed while removing process receipts from ranking."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import bind
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data

ROOT = Path("results/behavioral_masking")
FLOW = ROOT / "20261215_ecgc_flow_input_r01"
REPLAY = ROOT / "20261215_ecgc_inspect_replay_r01"
SEM = ROOT / "20261215_ecgc_semantic_r03"
OLD = ROOT / "20261215_ecgc_panel_r07"


def actions(choices):
    return [
        (r["host"], r["donor"], r["keep"], r["control"], r["variant"], r["read"])
        for r in choices
    ]


def check(job):
    sid, out = job
    pool, ws, index, _, manifest, obs = data(FLOW, sid)
    sources = tuple(
        interface_sources(pool["material"], BlobStore(manifest.parent / "blobs"))
    )

    def run(evidence, ideas=None):
        return select(
            ws,
            pool["material"],
            pool["sites"],
            pool["prior"],
            pool["issue"],
            sources,
            ideas,
            issues=[],
            observed=evidence,
        )

    chosen = run(obs)
    replay = read(REPLAY / sid / "choices.json")
    assert actions(chosen) == actions(replay), sid
    static = run({})
    base = actions(static)
    actual = actions(chosen)
    row = dict(
        choices=len(chosen),
        static=len(static),
        order_changed=actual != base,
        set_changed=set(actual) != set(base),
        first_changed=actual[:1] != base[:1],
        added=len(set(actual) - set(base)),
        lost=len(set(base) - set(actual)),
    )
    save(out / sid / "no_process.json", static)
    old = SEM / sid / "parsed.json"
    if old.exists():
        old_ws = read(OLD / sid / "workspace.json")
        original = {r["label"]: r["text"] for r in old_ws["uses"]}
        now = {r["label"]: r["text"] for r in ws["uses"]}
        draft = read(old)["selected"]
        retained = [
            (i, r)
            for i, r in enumerate(draft, 1)
            if all(
                r[k] in now and original.get(r[k]) == now[r[k]]
                for k in ["host", "donor"]
            )
        ]

        def mix(n):
            return run(
                obs, lambda: bind(ws, {"selected": [r for i, r in retained[:n]]})
            )

        mixture = mix(len(retained))
        save(out / sid / "mixed.json", mixture)
        save(out / sid / "first.json", mix(1))
        row["matching"] = [i for i, _ in retained]
        row["delivered_old"] = [
            i
            for i, c in retained
            if any(r.get("variant") == c["variant"] for r in mixture)
        ]
        row["delivered_program"] = [
            r["rank"] for r in mixture if r.get("path", {}).get("origin") == "program"
        ]
        row["unresolved"] = sum(
            r.get("path", {}).get("slot") == "unresolved" for r in mixture
        )
    return sid, row


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir()
    with ProcessPoolExecutor(8) as workers:
        rows = dict(
            workers.map(check, [(s, out) for s in read(FLOW / "inputs.json")["cases"]])
        )
    save(out / "summary.json", rows)
    print(
        sum(
            (
                Counter({k: v for k, v in r.items() if isinstance(v, int)})
                for r in rows.values()
            ),
            Counter(),
        )
    )
