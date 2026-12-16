"""One default-effort contract decision per pair. No test execution feedback."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.pair_guidance import SOURCE_COMPLETION, resolve_pair
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate


def main(panel, out):
    raw = read_json(panel / "inputs.json")
    cases = raw["cases"]
    out.mkdir()
    start = time.monotonic()
    maximum, initial, interval = (
        (1, 1, 30) if raw["system"] == SOURCE_COMPLETION else (5, 3, 6)
    )
    gate = XmcpGate(
        maximum, lambda: time.monotonic() - start, initial=initial, interval=interval
    )

    def job(sid):
        d = out / "requests" / sid
        marker = llm.request_window.set(gate.request)
        try:
            reply = llm.complete(
                raw["system"],
                cases[sid]["text"],
                d,
                root=Path.cwd(),
                model=llm.XMCP_FLASH,
            )
        except httpx.HTTPError as exc:
            return {"invalid": type(exc).__name__}
        except ValueError as exc:
            if not (d / "response.json").exists():
                raise
            return {"invalid": str(exc)[:160]}
        finally:
            llm.request_window.reset(marker)
        return resolve_pair(cases[sid], reply)

    with ThreadPoolExecutor(maximum) as pool:
        jobs = {
            pool.submit(job, s): s
            for s in sorted(cases, key=lambda s: bool(cases[s]["offer"]))
        }
        choices = {}
        for future in as_completed(jobs):
            sid = jobs[future]
            choice = choices[sid] = future.result()
            write_json(out / "requests" / sid / "decision.json", choice)
            status = choice.get("invalid") or (
                "G1" if choice == cases[sid]["offer"] else "new"
            )
            print(round(gate.now()), sid, status, gate.limit, flush=True)
    write_json(out / "choices.json", choices)
    write_json(out / "timing.json", {"time": gate.now(), "events": gate.events})


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
