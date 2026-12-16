"""Analyze coverage without generating or executing native probes."""

import argparse
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import acceptance_input
from eviweave.execution import BaseRepoReader
from experiments.behavioral_masking.construct_projection_20261212.run import MODEL, send
from research.v6_host_graft_20261206.case_inputs import (
    ROOT,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    load_blind_case_inputs,
)

CASES = sorted(SUITE_PY10 + SUITE_HOLDOUT13 + SUITE_DEV14)


def analyze(out, system, user):
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    raw = send(messages, [], out, "analysis")
    assert raw["model"] == MODEL
    choice = raw["choices"][0]
    if choice["finish_reason"] != "stop" or not choice["message"]["content"]:
        raise ValueError(f"incomplete analysis in {out}")
    (out / "notes.txt").write_text(choice["message"]["content"])
    return raw["usage"]["total_tokens"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--cases", nargs="+", default=CASES)
    args = parser.parse_args()
    start = time.monotonic()
    args.out.mkdir(parents=True)
    write_json(
        args.out / "plan.json",
        {
            "cases": args.cases,
            "model": MODEL,
            "index": str(args.index),
            "views": ["acceptance"],
            "workers": args.workers,
        },
    )
    for path in (Path(__file__), ROOT / "src/eviweave/contrast_design.py"):
        shutil.copyfile(path, args.out / path.name)
    with BaseRepoReader() as reader:
        tasks, pairs, slots, _ = load_blind_case_inputs(args.cases, repo_reader=reader)
    work = {}
    done = {}
    errors = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for sid in args.cases:
            out = args.out / "cases" / sid
            write_json(
                out / "checkpoint.json", slots[sid]["__delivered_slot__"]["checkpoint"]
            )
            evidence = read_json(args.index / f"{sid}.json")
            inputs = acceptance_input(tasks[sid], pairs[sid], evidence)
            job = pool.submit(analyze, out / "acceptance", *inputs)
            work[job] = f"{sid}/acceptance"
        for j in as_completed(work):
            name = work[j]
            try:
                done[name] = j.result()
                print(
                    len(done),
                    name,
                    done[name],
                    round(time.monotonic() - start),
                    flush=True,
                )
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                errors[name] = f"{type(exc).__name__} {str(exc)[:150]}"
                print(name, errors[name], flush=True)
    write_json(
        args.out / "summary.json",
        {"tokens": done, "errors": errors, "elapsed": time.monotonic() - start},
    )
    if errors:
        raise SystemExit("provider errors recorded")


if __name__ == "__main__":
    main()
