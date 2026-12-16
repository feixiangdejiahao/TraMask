"""Paired test construction on frozen upstream candidates. One request per probe."""

import argparse
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.path_trace import WITNESS, instrument_rows
from eviweave.probe import detect_slot_runner, wrap_stage3_atomic_test
from eviweave.relation_probe import SYSTEM, prompt
from experiments.behavioral_masking.combination_pool_20261215.project import POOL, read
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

DOC = Path("research/construct_format_20261215")
ARMS = ("pair", "prose", "card", "delta", "local")
RUNNER = {
    "S014": "Use Node streams for the mock input/output interfaces if needed. Do not import test helpers.",
    "S041": "In these /tmp scripts ./packages/core/src/index resolves from /app.",
    "S083": """The adapter is a browser script. For this runner, provide the globals as in A and load it via require('vm').runInThisContext(require('fs').readFileSync(require.resolve('../public/testem/qunit_adapter'), 'utf8') + '\\n;qunitAdapter;') to get the function. Do not assume CommonJS exports.""",
}


def inputs(sid, card, slot):
    a, b, keep, change, readout, delta = card
    pool = read(POOL / sid / "pool.pkl.gz")
    if not any(x["a"] == a and x["b"] == b for x in pool["qualified"]):
        raise ValueError(sid)
    dest = slot["files"][0]["destination"]
    pair = [pool["material"][j] for j in (a, b)]
    evidence = prompt(pair, {}, dest, detect_slot_runner(dest, slot["command"]), None)
    if sid in RUNNER:
        evidence += "\n\nRUNNER NOTE\n" + RUNNER[sid]
    card = f"KEEP  {keep}\nCHANGE  {change}\nREAD  {readout}"
    hints = {
        "pair": "",
        "prose": f"{keep} {change} {readout}",
        "card": card,
        "delta": delta,
        "local": card,
    }
    texts = {}
    for arm, hint in hints.items():
        source = (
            evidence
            if arm == "local"
            else "PUBLIC REQUEST\n" + pool["issue"] + "\n\n" + evidence
        )
        texts[arm] = redact(source + ("\n\nSTATIC MATCH\n" + hint if hint else ""))
    assert texts["card"].endswith(texts["local"])
    assert all(
        texts[x].startswith(texts["pair"] + "\n\nSTATIC MATCH\n")
        for x in ("prose", "card", "delta")
    )
    return texts


def generate(out, gate, key, slot, text, *, system=SYSTEM, requirements=None):
    sid, arm, _mask = key
    folder = out / "requests" / sid / arm
    marker = llm.request_window.set(gate.request)
    try:
        reply = llm.complete(
            system, text, folder, root=Path.cwd(), model=llm.XMCP_FLASH
        )
    except httpx.HTTPError as exc:
        return {"ok": False, "reason": type(exc).__name__}
    except ValueError as exc:
        if not (folder / "response.json").exists():
            raise
        return {"ok": False, "reason": str(exc)[:160]}
    finally:
        llm.request_window.reset(marker)
    if not all(isinstance(reply.get(k), str) for k in ("body", "imports")):
        return {"ok": False, "reason": "invalid program fields"}
    if system == WITNESS and reply["body"].strip():
        reply = instrument_rows(reply, slot["files"][0]["destination"], requirements)
    return wrap_stage3_atomic_test(
        reply, slot_dest=slot["files"][0]["destination"], slot_cmd=slot["command"]
    )


def run(out, rep):
    cards = read_json(DOC / "cards.json")
    slots = load_delivered_only_context(list(cards))
    texts = {s: inputs(s, v, slots[s]["__delivered_slot__"]) for s, v in cards.items()}
    rng = random.Random(2143 + rep)
    order = list(cards)
    rng.shuffle(order)
    batch = []
    for sid in order:
        labels = list(ARMS)
        rng.shuffle(labels)
        entries = [(sid, arm, f"Q{k}") for k, arm in enumerate(labels)]
        rng.shuffle(entries)
        batch.extend(entries)
    out.mkdir()
    write_json(
        out / "protocol.json",
        {
            "rep": rep,
            "order": batch,
            "model": llm.XMCP_FLASH,
            "cards": cards,
            "system": SYSTEM,
        },
    )
    start = time.monotonic()
    gate = XmcpGate(8, lambda: time.monotonic() - start, initial=5, interval=1.6)
    records = []
    with ThreadPoolExecutor(8) as workers:
        jobs = {
            workers.submit(
                generate,
                out,
                gate,
                k,
                slots[k[0]]["__delivered_slot__"],
                texts[k[0]][k[1]],
            ): k
            for k in batch
        }
        for j in as_completed(jobs):
            sid, arm, mask = jobs[j]
            result = j.result()
            d = out / "requests" / sid / arm
            key = {"case": sid, "rank": 1, "repeat": rep, "arm": mask}
            if result["ok"]:
                records.append(dict(**key, code=result["code"]))
            write_json(
                d / "trial.json",
                dict(**key, ok=result["ok"], reason=result.get("reason", "")),
            )
            print(
                round(time.monotonic() - start),
                sid,
                arm,
                result.get("reason", "ok"),
                gate.limit,
                flush=True,
            )
    write_json(
        out / "timing.json",
        {"seconds": time.monotonic() - start, "events": gate.events},
    )
    write_json(
        out / "frozen.json", sorted(records, key=lambda r: (r["case"], r["arm"]))
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("repeat", type=int, choices=(1, 2))
    args = parser.parse_args()
    run(args.out, args.repeat)
