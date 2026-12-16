"""Budgeted, submission-only contrast analysis. No generated scripts are run here."""

import argparse
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import (
    axis_input,
    binding_input,
    crossing_input,
    discrepancy_input,
    ranking_input,
    refinement_input,
    relation_input,
    weave_input,
)
from eviweave.execution import BaseRepoReader
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--intent", type=Path, required=True)
    parser.add_argument("--checks", type=Path, required=True)
    parser.add_argument("--choices", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", default=CASES)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--timeout", type=int, default=300)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--axes", action="store_true")
    mode.add_argument("--bind", type=Path)
    mode.add_argument("--cross", action="store_true")
    mode.add_argument("--relations", action="store_true")
    mode.add_argument("--rank", type=Path, nargs="+", metavar="VIEW")
    mode.add_argument("--refine", type=Path, metavar="RANKING")
    mode.add_argument("--weave", type=Path, nargs=4, metavar=("U", "C", "S", "X"))
    args = parser.parse_args()
    start = time.monotonic()
    args.out.mkdir(parents=True)
    write_json(
        args.out / "plan.json",
        {
            "model": llm.MODEL,
            "parameters": {
                k: [str(p) for p in v]
                if k in {"rank", "weave"} and v
                else str(v)
                if isinstance(v, Path)
                else v
                for k, v in vars(args).items()
            },
        },
    )
    for path in (Path(__file__), ROOT / "src/eviweave/contrast_design.py"):
        shutil.copyfile(path, args.out / path.name)
    with BaseRepoReader() as reader:
        tasks, pairs, slots, bases = load_blind_case_inputs(
            args.cases, repo_reader=reader
        )
        if args.refine or args.axes or args.bind:

            def inventory(sid):
                base = bases[sid]["__base_slot__"]["checkpoint"]
                return reader.paths_at(image_id=base["image_id"], head=base["head"])

            with ThreadPoolExecutor(max_workers=10) as pool:
                paths = dict(
                    zip(args.cases, pool.map(inventory, args.cases), strict=True)
                )

    def one(sid):
        root = args.intent / "cases" / sid
        dst = args.out / "cases" / sid
        cp = slots[sid]["__delivered_slot__"]["checkpoint"]
        assert cp == read_json(root / "checkpoint.json")
        write_json(dst / "checkpoint.json", cp)
        checks = read_json(args.checks / f"{sid}.json")["text"]
        choices = read_json(args.choices / f"{sid}.json")["text"]
        obligations = (root / "acceptance/notes.txt").read_text()
        if args.bind:
            src = args.bind / "cases" / sid
            assert read_json(src / "checkpoint.json") == cp
            selected = read_json(src / "selection.json")
            system, user = binding_input(tasks[sid], selected, checks, paths[sid])
        elif args.weave:
            selections = []
            for view in args.weave:
                folder = view / "cases" / sid
                assert read_json(folder / "checkpoint.json") == cp
                selections.append(read_json(folder / "selection.json"))
            system, user = weave_input(tasks[sid]["issue"], selections)
        elif args.axes:
            system, user = axis_input(tasks[sid], paths[sid])
        elif args.refine:
            src = args.refine / "cases" / sid
            assert read_json(src / "checkpoint.json") == cp
            draft = read_json(src / "selection.json")
            catalog = read_json(src / "request.json")["messages"][1]["content"]
            system, user = refinement_input(tasks[sid], draft, catalog, paths[sid])
        elif args.rank:
            views = {}
            for key, view in zip("HPD"[: len(args.rank)], args.rank, strict=True):
                folder = view / "cases" / sid
                assert read_json(folder / "checkpoint.json") == cp
                views[key] = read_json(folder / "parsed.json")
            system, user = ranking_input(tasks[sid]["issue"], obligations, views)
        elif args.relations:
            system, user = relation_input(tasks[sid], pairs[sid])
        elif args.cross:
            system, user = crossing_input(tasks[sid], pairs[sid], checks, choices)
        else:
            system, user = discrepancy_input(tasks[sid], checks, choices, obligations)
        result = llm.complete(
            system,
            redact(user),
            dst,
            root=ROOT,
            model=llm.MODEL,
            thinking=False,
            reasoning_effort="low",
            timeout=args.timeout,
        )
        if args.bind:
            for item, row in zip(selected, result["rows"], strict=True):
                item["binding"] = row
            write_json(dst / "selection.json", selected)
        elif args.rank or args.refine or args.axes or args.weave:
            selected = [
                {**item, "rank": n} for n, item in enumerate(result["selected"], 1)
            ]
            write_json(dst / "selection.json", selected)
        usage = read_json(dst / "usage.json")
        assert usage["response_model"] == llm.MODEL
        return usage["usage"]["total_tokens"]

    done, errors = {}, {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(one, s): s for s in args.cases}
        for j in as_completed(jobs):
            sid = jobs[j]
            try:
                done[sid] = j.result()
                print(
                    len(done),
                    sid,
                    done[sid],
                    round(time.monotonic() - start),
                    flush=True,
                )
            except (httpx.HTTPError, json.JSONDecodeError) as exc:
                errors[sid] = f"{type(exc).__name__} {str(exc)[:150]}"
                print(sid, errors[sid], flush=True)
    write_json(
        args.out / "summary.json",
        {"tokens": done, "errors": errors, "elapsed": time.monotonic() - start},
    )
    if errors:
        raise SystemExit("provider errors recorded")


if __name__ == "__main__":
    main()
