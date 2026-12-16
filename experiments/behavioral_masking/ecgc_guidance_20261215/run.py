"""Materialize exact historical controls or run a new author once, then freeze code."""

import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner
from eviweave.relation_probe import SYSTEM
from experiments.behavioral_masking.construct_format_20261215.execute import run
from experiments.behavioral_masking.construct_format_20261215.generate import (
    XmcpGate,
    generate,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

ROOT = Path("results/behavioral_masking")
RAW = ROOT / "20261215_ecgc_intervention_replay_r02"


def historical(sid, rep, text):
    for arm in ("pair", "card"):
        src = ROOT / f"20261215_construct_format_gen_r0{rep}/requests" / sid / arm
        q = read(src / "request.json")
        assert (
            q["model"] == llm.XMCP_FLASH
            and q["temperature"] == 0
            and "reasoning_effort" not in q
        )
        if q["messages"] == [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": text},
        ]:
            return arm
    return None


def ranked_prompt(dev, sid, rank, slot):
    r = read(dev / sid / "choices.json")[rank - 1]
    dest = slot["files"][0]["destination"]
    _, prompt = writer_input(
        read(RAW / sid / "uses.json"),
        r,
        dest,
        detect_slot_runner(dest, slot["command"]),
    )
    return redact(prompt)


def prepare(panel, dev, out):
    exp = read(panel / "inputs.json")
    assert exp["system"] == SYSTEM
    ctx = load_delivered_only_context(list(exp["cases"]))
    slots = {s: r["__delivered_slot__"] for s, r in ctx.items()}
    # Separate validation of changed guidance at the actual rank. These
    # requests have no manual instructions, original issue or runner notes.
    native = {"S014": 1, "S034": 4, "S038": 1, "S043": 1, "S072": 6}
    tasks = {}
    for sid, item in exp["cases"].items():
        texts = item["texts"].copy()
        if sid in native:
            texts["N"] = ranked_prompt(dev, sid, native[sid], slots[sid])
        for rep in [1, 2]:
            for arm, text in texts.items():
                tasks.setdefault((sid, rep, text), []).append(arm)
    rows = []
    for (sid, rep, text), arms in tasks.items():
        rows.append(
            {
                "sid": sid,
                "rep": rep,
                "text": text,
                "arms": arms,
                "rank": native[sid] if "N" in arms else 1,
                "history": historical(sid, rep, text),
            }
        )
    random.Random(3881).shuffle(rows)
    rows.sort(key=lambda r: (r["rep"], "N" not in r["arms"]))
    save(out / "plan.json", rows)
    return slots, rows


def main(panel, dev, out):
    out.mkdir()
    slots, rows = prepare(panel, dev, out)
    execute(out, slots, rows, maximum=6, initial=4)


def execute(out, slots, rows, *, maximum, initial, system=SYSTEM, interval=6):
    active = [r for r in rows if not r["history"]]
    print(len(rows), "unique trials", len(active), "new requests", flush=True)
    start = time.monotonic()
    gate = XmcpGate(
        maximum, lambda: time.monotonic() - start, initial=initial, interval=interval
    )

    def author(r):
        sid = r["sid"]
        key = "".join(r["arms"]) + str(r["rep"])
        result = generate(out, gate, (sid, key, None), slots[sid], r["text"], system=system)
        loc = out / "requests" / sid / key
        save(
            loc / "trial.json", {"ok": result["ok"], "reason": result.get("reason", "")}
        )
        frozen = []
        if result["ok"]:
            frozen = [
                {
                    "case": sid,
                    "rank": r["rank"],
                    "repeat": r["rep"],
                    "arm": key,
                    "code": result["code"],
                }
            ]
        save(loc / "frozen.json", frozen)
        return loc

    with ThreadPoolExecutor(maximum) as writers, ThreadPoolExecutor(3) as evals:
        jobs = [writers.submit(author, r) for r in active]
        replay = []
        for job in as_completed(jobs):
            loc = job.result()
            print(
                round(gate.now()),
                loc.parent.name,
                loc.name,
                read(loc / "trial.json"),
                gate.limit,
                flush=True,
            )
            if read(loc / "trial.json")["ok"]:
                replay.append(evals.submit(run, loc, loc / "run", 3))
        save(out / "timing.json", {"time": gate.now(), "events": gate.events})
        for job in replay:
            job.result()
    save(
        out / "completed.json",
        {"trials": len(rows), "requested": len(active), "executed": len(replay)},
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
