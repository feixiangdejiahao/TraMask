"""One shared, rate-limited semantic ranking pass. No benchmark labels or reference data."""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.ecgc_20261215.transcript import bind


def run_case(panel, out, gate):
    prompt = read_json(panel / "request.json")
    d = out / panel.name
    marker = llm.request_window.set(gate.request)
    try:
        reply = llm.complete(
            prompt["system"], prompt["prompt"], d, root=Path.cwd(), model=llm.XMCP_FLASH
        )
    except httpx.HTTPError as exc:
        return {"error": str(exc)[:175]}
    except ValueError as exc:
        if not (d / "response.json").exists():
            raise
        return {"error": str(exc)[:175]}
    finally:
        llm.request_window.reset(marker)
    if not isinstance(reply.get("selected"), list):
        return {"error": "invalid ranking response"}
    selected = bind(read_json(panel / "workspace.json"), reply)
    write_json(d / "choices.json", selected)
    return {"n": len(selected), "invalid": sum("invalid" in r for r in selected)}


def run(source, out, cases, maximum):
    files = sorted(
        p.parent
        for p in source.glob("S*/request.json")
        if cases is None or p.parent.name in cases
    )
    if cases:
        assert len(files) == len(cases)
    out.mkdir()
    limits = {"initial": min(4, maximum), "maximum": maximum, "interval": 3.0}
    write_json(
        out / "batch.json",
        {"source": str(source), "cases": [p.name for p in files], "gate": limits},
    )
    start = time.monotonic()
    gate = XmcpGate(now=lambda: time.monotonic() - start, **limits)
    reports = {}
    with ThreadPoolExecutor(maximum) as pool:
        jobs = {pool.submit(run_case, p, out, gate): p for p in files}
        for job in as_completed(jobs):
            sid = jobs[job].name
            reports[sid] = job.result()
            print(
                round(time.monotonic() - start),
                sid,
                reports[sid],
                gate.limit,
                flush=True,
            )
    write_json(
        out / "summary.json",
        {"seconds": time.monotonic() - start, "cases": reports, "events": gate.events},
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cases", nargs="+")
    p.add_argument("--workers", type=int, default=6)
    a = p.parse_args()
    run(a.source, a.out, a.cases, a.workers)
