"""Dispatch a named supplemental batch once. A 429 never selects another model or answer."""

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.pair_guidance import resolve_pair
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.construct_format_20261215.execute import run
from experiments.behavioral_masking.construct_format_20261215.generate import generate
from experiments.behavioral_masking.ecgc_guidance_20261215.blind import identity
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context

ROOT = Path("results/behavioral_masking")
PREFIX = "20261215_ecgc_completion_"
PANELS = {"plan": "panel_r02", "contract": "source_r01"}
WRITERS = ("trial", "native", "protocol", "semantic", "supplement")


def old(group):
    return ROOT / (PREFIX + group + "_r01")


def panel(group):
    return read(ROOT / (PREFIX + PANELS[group]) / "inputs.json")["cases"]


def missing():
    jobs = []
    for group in (*PANELS, *WRITERS):
        rows = (
            {}
            if group in PANELS
            else {(r["sid"], identity(r)): r for r in read(old(group) / "plan.json")}
        )
        for f in sorted((old(group) / "requests").rglob("http.json")):
            if read(f)["status"] != 429:
                continue
            sid, *name = f.parent.relative_to(old(group) / "requests").parts
            row = rows[sid, name[0]] if name else None
            jobs.append(
                {
                    "group": group,
                    "sid": sid,
                    "row": row,
                    "request": str(f.with_name("request.json")),
                }
            )
    return jobs


def location(root, job):
    d = root / job["group"] / "requests" / job["sid"]
    return d / identity(job["row"]) if job["row"] else d


def launch(out, jobs, maximum):
    assert jobs
    out.mkdir()
    save(out / "batch.json", jobs)
    slots = load_delivered_only_context(sorted({j["sid"] for j in jobs if j["row"]}))
    start = time.monotonic()
    gate = XmcpGate(
        maximum, lambda: time.monotonic() - start, initial=min(2, maximum), interval=13
    )

    def submit(j):
        d = location(out, j)
        sid = j["sid"]
        q = read(j["request"])
        system, body = (m["content"] for m in q["messages"])
        if j["row"] is None:
            current = (
                read(j["panel"])["cases"] if "panel" in j else panel(j["group"])
            )[sid]
            assert current["text"] == body
            marker = llm.request_window.set(gate.request)
            try:
                answer = llm.complete(
                    system, body, d, root=Path.cwd(), model=llm.XMCP_FLASH
                )
            except httpx.HTTPStatusError as exc:
                result = {"invalid": type(exc).__name__}
            finally:
                llm.request_window.reset(marker)
            if (d / "parsed.json").exists():
                result = resolve_pair(current, answer)
            save(d / "decision.json", result)
        else:
            row = j["row"]
            assert body == row["text"]
            arm = identity(row)
            result = generate(
                out / j["group"],
                gate,
                (sid, arm, None),
                slots[sid]["__delivered_slot__"],
                body,
                system=system,
                requirements=row.get("requirements"),
            )
            save(
                d / "trial.json",
                {"ok": result["ok"], "reason": result.get("reason", "")},
            )
            frozen = (
                [
                    {
                        "case": sid,
                        "rank": row["rank"],
                        "repeat": row["rep"],
                        "arm": arm,
                        "code": result["code"],
                    }
                ]
                if result["ok"]
                else []
            )
            save(d / "frozen.json", frozen)
        assert q == read(d / "request.json")
        return d, j

    with ThreadPoolExecutor(maximum) as requests, ThreadPoolExecutor(2) as executions:
        pending = [requests.submit(submit, j) for j in jobs]
        runs = []
        for f in as_completed(pending):
            d, job = f.result()
            print(
                round(gate.now()),
                d.relative_to(out),
                read(d / "http.json")["status"],
                gate.limit,
                flush=True,
            )
            if (d / "frozen.json").exists() and read(d / "frozen.json"):
                trace = "requirements" in job["row"]
                runs.append(
                    executions.submit(
                        run, d, d / "run", 3, delivered=slots if trace else None
                    )
                )
        for r in runs:
            r.result()
    save(
        out / "completed.json",
        {"sent": len(jobs), "executed": len(runs), "events": gate.events},
    )


if __name__ == "__main__":
    spec, dest, cap = sys.argv[1:]
    launch(Path(dest), missing() if spec == "original" else read(spec), int(cap))
