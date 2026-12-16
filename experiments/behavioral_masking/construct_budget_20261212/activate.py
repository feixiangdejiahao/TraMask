"""Check each proposed contrast in isolation. No generated test code or execution."""

import argparse
import json
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import activation_input, binding_input, ground_contrast
from eviweave.execution import BaseRepoReader
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--ranked", type=Path, required=True)
    parser.add_argument("--views", type=Path, nargs=4, required=True)
    parser.add_argument("--checks", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument(
        "--bindings",
        type=Path,
        help="Use archived matched inputs alone, without generating optional variations.",
    )
    args = parser.parse_args()
    start = time.monotonic()
    args.out.mkdir(parents=True)
    write_json(
        args.out / "plan.json",
        {
            "model": llm.MODEL,
            "cases": CASES,
            "ranked": str(args.ranked),
            "views": [str(v) for v in args.views],
            "checks": str(args.checks),
            "workers": args.workers,
            "bindings": str(args.bindings) if args.bindings else None,
        },
    )
    for path in (Path(__file__), ROOT / "src/eviweave/contrast_design.py"):
        shutil.copyfile(path, args.out / path.name)

    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            CASES, repo_reader=reader
        )

        def inventory(sid):
            cp = bases[sid]["__base_slot__"]["checkpoint"]
            return reader.paths_at(image_id=cp["image_id"], head=cp["head"])

        with ThreadPoolExecutor(max_workers=10) as pool:
            paths = dict(zip(CASES, pool.map(inventory, CASES), strict=True))

    selected, checks = {}, {}
    for sid in CASES:
        rank_dir = args.ranked / "cases" / sid
        cp = delivered[sid]["__delivered_slot__"]["checkpoint"]
        assert read_json(rank_dir / "checkpoint.json") == cp
        write_json(args.out / "cases" / sid / "checkpoint.json", cp)
        selected[sid] = read_json(rank_dir / "selection.json")
        checks[sid] = read_json(args.checks / f"{sid}.json")["text"]
        provenance = {}
        for label, folder in zip("UCSX", args.views, strict=True):
            view = folder / "cases" / sid
            assert read_json(view / "checkpoint.json") == cp
            for entry in read_json(view / "selection.json"):
                provenance[label + str(entry["rank"])] = entry["sources"]
        for item in selected[sid]:
            labels = " ".join(provenance[k] for k in item["sources"].split())
            item["pair_ranks"] = sorted(
                set(map(int, re.findall(r"\bP(\d+)\b", labels)))
            )

    if args.bindings:
        # Reconstruct the original request from the ranked questions alone.
        # Its result is reusable only if no optional variation entered the prompt.
        for sid, items in selected.items():
            system, user = binding_input(tasks[sid], items, checks[sid], paths[sid])
            src = args.bindings / "cases" / sid
            request = read_json(src / "request.json")
            if request["messages"] != [
                {"role": "system", "content": system},
                {"role": "user", "content": redact(user)},
            ]:
                raise ValueError(f"{sid}: different binding input without activation")
            for item, row in zip(
                items, read_json(src / "parsed.json")["rows"], strict=True
            ):
                item["binding"] = row
            write_json(args.out / "cases" / sid / "selection.json", items)
        write_json(args.out / "summary.json", {"matched_requests": len(selected)})
        return

    def one(sid, item):
        dst = args.out / "cases" / sid / f"{item['rank']:02d}"
        uses, _ = ground_contrast(item, pairs[sid], checks[sid])
        system, user = activation_input(tasks[sid], item, uses, paths[sid])
        response = llm.complete(
            system,
            redact(user),
            dst,
            root=ROOT,
            model=llm.MODEL,
            thinking=False,
            reasoning_effort="low",
            timeout=480,
        )
        item["variation"] = response["variation"]
        usage = read_json(dst / "usage.json")
        assert usage["response_model"] == llm.MODEL
        return usage["usage"]["total_tokens"]

    done, errors = {}, {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {
            pool.submit(one, sid, selected[sid][i]): f"{sid}/{i + 1:02d}"
            for i in range(10)
            for sid in CASES
        }
        for job in as_completed(jobs):
            key = jobs[job]
            try:
                done[key] = job.result()
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                errors[key] = f"{type(exc).__name__} {str(exc)[:150]}"
                print(key, errors[key], flush=True)
            if (len(done) + len(errors)) % 20 == 0:
                print(
                    len(done), len(errors), round(time.monotonic() - start), flush=True
                )
    write_json(
        args.out / "summary.json",
        {"tokens": done, "errors": errors, "elapsed": time.monotonic() - start},
    )
    if errors:
        raise SystemExit("provider errors recorded")
    for sid in CASES:
        write_json(args.out / "cases" / sid / "selection.json", selected[sid])


if __name__ == "__main__":
    main()
