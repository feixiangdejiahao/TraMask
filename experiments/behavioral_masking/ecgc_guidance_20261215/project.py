"""Freeze paired author requests. The 13 pairs are fixed by the earlier study.
The manual change and read are used only in arm E, never for choosing a proposal.
"""

import re
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.activation import preserve_activation
from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from eviweave.consumer_context import interface_sources
from eviweave.path_selection import select
from eviweave.probe import detect_slot_runner
from eviweave.relation_probe import SYSTEM, prompt
from experiments.behavioral_masking.construct_format_20261215.generate import (
    DOC,
    RUNNER,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_flow_20261215.prepare import data
from experiments.behavioral_masking.ecgc_intervention_20261215.handoff import (
    FLOW,
    OLD,
    RAW,
    ROOT,
    read,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

BEFORE = ROOT / "20261215_ecgc_intervention_dev_r04"


def fixed(pool, a, b, observed, manifest):
    p = pool["material"]
    # Use these two actual programs and no other positions. U is the host.
    ws = {
        "indices": [a],
        "neighbors": [b],
        "uses": [dict(p[a], label="U1"), dict(p[b], label="X1")],
    }
    sites = pool["sites"]
    sources = interface_sources(p, BlobStore(manifest.parent / "blobs"))
    issues = []
    rows = select(
        ws,
        p,
        sites,
        pool["prior"],
        pool["issue"],
        sources,
        issues=issues,
        observed=observed,
    )
    assert not issues, issues
    return rows[0] if rows else None


def historical(sid, pair):
    original = {p["label"]: p for p in read_json(RAW / sid / "uses.json")}
    for r in read_json(BEFORE / sid / "choices.json"):
        keys = (r["host"], r["donor"])
        # Same tests in two source versions may have different imports.
        if all(
            (original[k]["path"], original[k]["name"]) == (p["path"], p["name"])
            and original[k]["text"].encode()[slice(*point["span"])]
            in p["text"].encode()
            for k, p, point in zip(
                keys, pair, [r["path"]["at"], r["path"]["from_use"]], strict=True
            )
        ):
            return r


def card_text(row):
    if row is None:
        return ""

    def render(s):
        return re.sub(
            r"\b(?:U|X)\d+\b",
            lambda m: {row["host"]: "A", row["donor"]: "B"}[m.group()],
            s,
        )

    keep = (row["keep"] + " " + row["control"]).strip()
    return render(f"KEEP  {keep}\nCHANGE  {row['variant']}\nREAD  {row['read']}")


def task(job):
    sid, slot = job
    pool, _, _, _, manifest, observed = data(FLOW, sid)
    old = read(OLD / sid / "pool.pkl.gz")
    i, j, keep, change, readout, _ = read_json(DOC / "cards.json")[sid]
    pair = [old["material"][k] for k in (i, j)]
    pos = {p["id"]: k for k, p in enumerate(pool["material"])}
    a, b = [pos[p["id"]] for p in pair]
    fresh = [pool["material"][k] for k in (a, b)]
    flow = fixed(pool, a, b, observed, manifest)
    recovered = preserve_activation([flow], pool["material"])[0] if flow else None
    c = flow if pair == fresh else fixed(old, i, j, {}, manifest)
    base = historical(sid, pair)
    identity = {
        "host": "A",
        "donor": "B",
        "a": a,
        "b": b,
        "control": "",
        "variant": change,
        "read": readout,
    }
    manual = preserve_activation([dict(identity, keep=keep)], pool["material"])[0]
    # A missing experiment stays missing. With setup evidence alone the
    # author retains the original job of deciding the experiment.
    setup = preserve_activation([dict(identity, keep="")], pool["material"])[0][
        "keep"
    ].strip()
    dest = slot["files"][0]["destination"]

    def material(parts):
        text = (
            "PUBLIC REQUEST\n"
            + old["issue"]
            + "\n\n"
            + prompt(parts, {}, dest, detect_slot_runner(dest, slot["command"]), None)
        )
        if sid in RUNNER:
            text += "\n\nRUNNER NOTE\n" + RUNNER[sid]
        return text

    def render(parts, row):
        return redact(
            material(parts) + ("\n\nSTATIC MATCH\n" + card_text(row) if row else "")
        )

    texts = {
        "A": render(pair, None),
        "B": render(pair, base),
        "C": render(pair, c),
        "D": render(fresh, recovered)
        if recovered
        else redact(
            material(fresh) + ("\n\nEXECUTION CONTEXT\n" + setup if setup else "")
        ),
        "E": render(fresh, manual),
    }
    assert (
        texts["A"]
        == read_json(
            ROOT / f"20261215_construct_format_gen_r01/requests/{sid}/pair/request.json"
        )["messages"][1]["content"]
    )
    return sid, {
        "texts": texts,
        "previous": card_text(base),
        "automatic": card_text(c),
        "with_setup": card_text(recovered),
        "setup": setup,
    }


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir()
    sids = list(read_json(DOC / "cards.json"))
    slots = load_delivered_only_context(sids)
    with ProcessPoolExecutor(5) as jobs:
        results = dict(
            jobs.map(task, [(s, slots[s]["__delivered_slot__"]) for s in sids])
        )
    write_json(out / "inputs.json", {"system": SYSTEM, "cases": results})
    for s, r in results.items():
        print(
            s,
            bool(r["previous"]),
            bool(r["automatic"]),
            bool(r["setup"]),
            len(set(r["texts"].values())),
            r["automatic"].partition("CHANGE  ")[2][:80],
        )
