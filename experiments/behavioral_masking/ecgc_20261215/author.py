"""Translate selected, frozen guidance into two-row probes, one request per rank."""

import argparse
import csv
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import writer_input
from eviweave.probe import detect_slot_runner, wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def inputs(panel, semantic, selection):
    with selection.open() as f:
        keys = [(r["sid"], int(r["rank"])) for r in csv.DictReader(f, delimiter="\t")]
    if not keys or len(keys) != len(set(keys)):
        raise ValueError("Expected distinct (sid, rank) rows in the replay selection")
    slots = load_delivered_only_context(list(dict.fromkeys(s for s, _ in keys)))
    evidence = {}
    for sid in slots:
        uses = read_json(panel / sid / "uses.json")
        ranks = {r["rank"]: r for r in read_json(semantic / sid / "choices.json")}
        evidence[sid] = uses, ranks
    for sid, rank in keys:
        uses, ranks = evidence[sid]
        slot = slots[sid]["__delivered_slot__"]
        dest = slot["files"][0]["destination"]
        runner = detect_slot_runner(dest, slot["command"])
        system, text = writer_input(uses, ranks[rank], dest, runner)
        yield (sid, rank), (system, redact(text), dest, slot["command"])


def author(folder, gate, system, text, dest, command):
    marker = llm.request_window.set(gate.request)
    try:
        reply = llm.complete(
            system, text, folder, root=Path.cwd(), model=llm.XMCP_FLASH
        )
    except httpx.HTTPError as exc:
        return {"ok": False, "reason": str(exc)[:175]}
    except ValueError as exc:
        if not (folder / "response.body").exists():
            raise
        return {"ok": False, "reason": str(exc)[:175]}
    finally:
        llm.request_window.reset(marker)
    if not all(isinstance(reply.get(k), str) for k in ("body", "imports")):
        return {"ok": False, "reason": "invalid program fields"}
    return wrap_stage3_atomic_test(reply, slot_dest=dest, slot_cmd=command)


def run(panel, semantic, selection, out, workers=6, dry_run=False):
    batch = dict(inputs(panel, semantic, selection))
    out.mkdir()
    write_json(
        out / "batch.json",
        {
            "panel": str(panel),
            "semantic": str(semantic),
            "selection": str(selection),
            "keys": list(batch),
            "model": llm.XMCP_FLASH,
            "workers": workers,
            "dry_run": dry_run,
        },
    )
    folders = {k: out / "requests" / k[0] / f"P{k[1]}" for k in batch}
    if dry_run:
        for k, (system, text, _, _) in batch.items():
            write_json(folders[k] / "input.json", {"system": system, "prompt": text})
        print(f"Prepared {len(batch)} prompts without sending requests.")
        return

    start = time.monotonic()
    gate = XmcpGate(
        workers, lambda: time.monotonic() - start, initial=min(5, workers), interval=1.6
    )
    frozen = []
    with ThreadPoolExecutor(workers) as pool:
        jobs = {
            pool.submit(author, folders[k], gate, *args): k for k, args in batch.items()
        }
        for job in as_completed(jobs):
            sid, rank = jobs[job]
            item = {"case": sid, "rank": rank, "repeat": 1, "arm": "guided"}
            result = job.result()
            if result["ok"]:
                frozen.append(dict(item, code=result.pop("code")))
            write_json(folders[sid, rank] / "trial.json", {**item, **result})
            print(
                round(time.monotonic() - start),
                sid,
                rank,
                result.get("reason", "ok"),
                gate.limit,
                flush=True,
            )
    write_json(
        out / "frozen.json", sorted(frozen, key=lambda r: (r["case"], r["rank"]))
    )
    write_json(
        out / "summary.json",
        {
            "seconds": time.monotonic() - start,
            "planned": len(batch),
            "frozen": len(frozen),
            "events": gate.events,
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("semantic", type=Path)
    parser.add_argument("selection", type=Path, help="TSV with sid and rank columns")
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--dry-run", action="store_true")
    run(**vars(parser.parse_args()))
