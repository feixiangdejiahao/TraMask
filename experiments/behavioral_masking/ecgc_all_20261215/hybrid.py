"""One gated ranking request per eligible frozen input, independent of outcomes."""

import argparse
import gzip
import pickle
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import bind
from experiments.behavioral_masking.ecgc_all_20261215.panel import (
    GLM,
    RESTRICTED,
    TRIALS,
)

ROOT = TRIALS.parent / "20261215_ecgc_all"
SKIP = {RESTRICTED, "bandit-interprocedural-taint-checks"}


def deliveries():
    originals = read_json(TRIALS / "trials.json")
    rows = [r for r in originals if r["model"] != GLM] + read_json(
        Path(f"{ROOT}_glm_r01/trials.json")
    )
    assert len({(r["model"], r["task"]) for r in rows}) == len(rows) == 339
    return {sha256(r["trial"].encode()).hexdigest()[:16]: r for r in rows}


def evaluate(panel, reply):
    with gzip.open(panel / "inputs.pkl.gz", "rb") as f:
        ws, programs, sites, prior, issue, sources = pickle.load(f)
    draft = bind(ws, reply)
    stats = {}
    chosen = select(
        ws,
        programs,
        sites,
        prior,
        issue,
        sources,
        lambda: draft,
        issues=[],
        observed={},
        study=stats,
    )
    assert len(chosen) <= 10 and stats["needs_contract"]
    return draft, chosen


def run(panel, out, gate, options):
    d = out / panel.name
    record = read_json(panel / "stats.json")
    if not record["eligible"] or not record["needs_contract"]:
        d.mkdir()
        write_json(d / "choices.json", read_json(panel / "pure.json"))
        return {"status": "no_host" if not record["eligible"] else "self_contained"}
    p = read_json(panel / "request.json")
    marker = llm.request_window.set(gate.request)
    try:
        reply = llm.complete(
            p["system"],
            p["prompt"],
            d,
            root=Path.cwd(),
            **options,
        )
    except httpx.HTTPStatusError as err:
        return {"status": "http", "code": err.response.status_code}
    except httpx.HTTPError as err:
        return {"status": "budget" if not d.exists() else type(err).__name__}
    except ValueError as err:
        if not (d / "response.json").exists():
            raise
        return {"status": "malformed", "reason": str(err)[:120]}
    finally:
        llm.request_window.reset(marker)
    if not isinstance(reply, dict) or not isinstance(reply.get("selected"), list):
        return {"status": "invalid_schema"}
    draft, chosen = evaluate(panel, reply)
    write_json(d / "draft.json", draft)
    write_json(d / "choices.json", chosen)
    return {
        "status": "ranked",
        "n": len(chosen),
        "invalid": sum("invalid" in r for r in chosen),
    }


def main():
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("inputs", type=Path, nargs="+")
    p.add_argument("--skip-batch", type=Path, nargs="*", default=[])
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--model", choices=[llm.MODEL, llm.XMCP_FLASH], default=llm.MODEL)
    p.add_argument("--effort", choices=["none", "low"])
    p.add_argument("--interval", type=float, default=3.0)
    args = p.parse_args()
    options = {"model": args.model, "reasoning_effort": args.effort}
    main = deliveries()
    exclude = {
        key for d in args.skip_batch for key in read_json(d / "batch.json")["cases"]
    }
    cases = {}
    for directory in args.inputs:
        for f in directory.glob("*/stats.json"):
            key = f.parent.name
            if key not in main or main[key]["task"] in SKIP or key in exclude:
                continue
            if key in cases:
                assert (
                    read_json(Path(cases[key]) / "stats.json")["request_sha256"]
                    == read_json(f)["request_sha256"]
                )
                assert read_json(Path(cases[key]) / "pure.json") == read_json(
                    f.parent / "pure.json"
                )
                continue
            assert read_json(f)["trial"] == main[key]["trial"]
            cases[key] = str(f.parent)
    cases = dict(sorted(cases.items()))
    args.out.mkdir()
    limits = {
        "initial": min(args.workers, 4),
        "maximum": args.workers,
        "interval": args.interval,
    }
    write_json(
        args.out / "batch.json", {"cases": cases, "gate": limits, "options": options}
    )
    start = time.monotonic()
    gate = XmcpGate(now=lambda: time.monotonic() - start, **limits)
    reports = {}
    with ThreadPoolExecutor(args.workers) as pool:
        futures = {
            pool.submit(run, Path(loc), args.out, gate, options): key
            for key, loc in cases.items()
        }
        for job in as_completed(futures):
            key = futures[job]
            row = job.result()
            reports[key] = row
            write_json(args.out / key / "status.json", row)
            print(
                len(reports),
                round(time.monotonic() - start),
                key,
                row,
                gate.limit,
                flush=True,
            )
    write_json(
        args.out / "summary.json",
        {"seconds": time.monotonic() - start, "cases": reports, "events": gate.events},
    )


if __name__ == "__main__":
    main()
