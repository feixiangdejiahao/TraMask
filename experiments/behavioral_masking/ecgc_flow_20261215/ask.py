"""One gated request per input. Preserve failures. No retries or reasoning override."""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate


def run(source, out, gate):
    item = read_json(source / "request.json")
    marker = llm.request_window.set(gate.request)
    try:
        result = llm.complete(**item, out=out, model=llm.XMCP_FLASH, root=Path.cwd())
    except httpx.HTTPStatusError as e:
        return {"status": "http", "code": e.response.status_code}
    except httpx.HTTPError as e:
        return {
            "status": type(e).__name__ if (out / "request.json").exists() else "budget"
        }
    except ValueError as e:
        if not (out / "response.json").exists():
            raise
        return {"status": "malformed", "reason": str(e)[:200]}
    finally:
        llm.request_window.reset(marker)
    if not isinstance(result, dict) or not isinstance(result.get("selected"), list):
        return {"status": "schema"}
    return {"status": "ok", "n": len(result["selected"])}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--interval", type=float, default=18)
    p.add_argument("--workers", type=int, default=5)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--end", type=int)
    args = p.parse_args()
    start = time.monotonic()

    def elapsed():
        return time.monotonic() - start

    args.out.mkdir()
    cases = read_json(args.source / "inputs.json")["cases"][args.start : args.end]
    config = dict(
        initial=min(4, args.workers), maximum=args.workers, interval=args.interval
    )
    gate = XmcpGate(now=elapsed, **config)
    write_json(
        args.out / "batch.json",
        dict(inputs=str(args.source), cases=cases, gate=config, model=llm.XMCP_FLASH),
    )
    completed = {}
    with ThreadPoolExecutor(args.workers) as workers:
        jobs = {
            workers.submit(run, args.source / sid, args.out / sid, gate): sid
            for sid in cases
        }
        for job in as_completed(jobs):
            sid = jobs[job]
            row = job.result()
            write_json(args.out / sid / "status.json", row)
            completed[sid] = row
            print(len(completed), sid, row, round(elapsed()), gate.limit, flush=True)
    write_json(
        args.out / "summary.json",
        dict(seconds=elapsed(), events=gate.events, cases=completed),
    )


if __name__ == "__main__":
    main()
