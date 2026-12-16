"""One planning call using the exact blind input of the two-call trial."""

import argparse
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from eviweave import linked_trace, llm
from eviweave.artifacts import read_json, write_json
from eviweave.transfer import malformed_uses
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import SAMPLE
from research.v6_host_graft_20261206.case_inputs import ROOT


def plan(src, dst, case):
    source = src / "cases" / case
    target = dst / case
    req = read_json(source / "trace/request.json")
    system, content = (m["content"] for m in req["messages"])
    assert system == linked_trace.TRACE
    assert req["model"] == llm.MODEL and not {
        "reasoning_effort",
        "thinking",
    }.intersection(req)
    try:
        reply = llm.complete(
            linked_trace.DIRECT, content, target, root=ROOT, timeout=540
        )
    except httpx.HTTPError as exc:
        write_json(target / "failure.json", {"error": type(exc).__name__})
        return
    except ValueError as exc:
        if not (target / "response.json").exists():
            raise
        write_json(target / "failure.json", {"error": str(exc)[:180]})
        return
    error = malformed_uses(reply)
    if error:
        write_json(target / "failure.json", {"error": error})
        return
    selected = linked_trace.direct_experiments(
        reply, read_json(source / "evidence.json")
    )
    write_json(target / "selection.json", selected)
    print(case, "valid", sum("invalid" not in q for q in selected), flush=True)


def compare(src, dst, cases):
    rows = []
    for case in cases:
        old = src / "cases" / case
        for arm, folder, calls in [
            ("two", old, [old / k for k in ("trace", "design") if (old / k).exists()]),
            ("one", dst / case, [dst / case]),
        ]:
            selected = folder / "selection.json"
            valid = (
                sum("invalid" not in q for q in read_json(selected))
                if selected.exists()
                else 0
            )
            uses = [
                read_json(p / "usage.json")["usage"]
                for p in calls
                if (p / "usage.json").exists()
            ]
            seconds = [
                read_json(p / "http.json")["seconds"]
                for p in calls
                if (p / "http.json").exists()
            ]
            rows.append(
                {
                    "case": case,
                    "sample": "fixed" if case in SAMPLE else "failed_plan",
                    "arm": arm,
                    "valid": valid,
                    "calls": len(calls),
                    "usage_records": len(uses),
                    "seconds": round(sum(seconds), 3)
                    if len(seconds) == len(calls)
                    else "",
                    "tokens": sum(u["total_tokens"] for u in uses),
                    "cached": sum(u["prompt_cache_hit_tokens"] for u in uses),
                    "reasoning": sum(
                        u["completion_tokens_details"]["reasoning_tokens"] for u in uses
                    ),
                }
            )
    table(dst / "times.tsv", rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    src = args.run / "plan"
    assert (args.run / "freeze.txt").exists()
    failed = sorted(set(read_json(src / "plan.json")["failures"]) - set(SAMPLE))
    cases = [*SAMPLE, *failed]
    args.out.mkdir(parents=True)
    for f in (Path(__file__), Path(linked_trace.__file__)):
        shutil.copyfile(f, args.out / f.name)
    write_json(
        args.out / "protocol.json",
        {
            "scope": "planning only",
            "input": str(src),
            "fixed": SAMPLE,
            "failed_plan": failed,
            "workers": 6,
            "model": llm.MODEL,
        },
    )
    with ThreadPoolExecutor(6) as pool:
        jobs = [pool.submit(plan, src, args.out, sid) for sid in cases]
        for job in jobs:
            job.result()
    compare(src, args.out, cases)


if __name__ == "__main__":
    main()
