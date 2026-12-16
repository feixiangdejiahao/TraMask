"""Fresh, submission-only Construct run. Each case is frozen before separate evaluation."""

import argparse
import json
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave.agentic_construct import run_agentic_construct, run_local_edits
from eviweave.artifacts import read_json, write_json
from eviweave.execution import BaseRepoReader
from eviweave.verification_history import revisit
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    ROOT,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    load_blind_case_inputs,
)
from research.v6_host_graft_20261206.exp_runtime import chat_turn_llm, run_in_slot

MODEL = "ds/deepseek-flash"


def send(messages, tools, directory, tag, *, model=MODEL, reasoning_effort=None):
    # Strip incidental credentials or addresses even in tool-returned lines.
    public = [{**m, "content": redact(m["content"])} for m in messages]
    return chat_turn_llm(public, tools, directory, root=ROOT, model=model, turn_tag=tag,
                         reasoning_effort=reasoning_effort)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--cases", default="ALL37")
    parser.add_argument("--tests", type=int, default=6)
    parser.add_argument("--turns", type=int, default=12)
    parser.add_argument(
        "--previous",
        type=Path,
        nargs="+",
        help="Frozen submission-only Construct runs, in order",
    )
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--local-edits", action="store_true")
    args = parser.parse_args()
    cases = (
        SUITE_PY10 + SUITE_HOLDOUT13 + SUITE_DEV14
        if args.cases == "ALL37"
        else args.cases.split(",")
    )
    if len(cases) != len(set(cases)):
        raise ValueError("duplicate case")
    out = args.out
    out.mkdir(parents=True)
    start = time.monotonic()
    write_json(
        out / "plan.json",
        {
            "model": MODEL,
            "local_edits": args.local_edits,
            "index": str(args.index),
            "previous": [str(p) for p in args.previous or []],
            "cases": cases,
            "workers": args.workers,
            "tests": args.tests,
            "turns": args.turns,
        },
    )
    for path in [
        Path(__file__),
        ROOT / "src/eviweave/usage_projection.py",
        ROOT / "src/eviweave/agentic_construct.py",
        ROOT / "src/eviweave/verification_history.py",
    ]:
        shutil.copyfile(path, out / path.name)
    semaphore = threading.Semaphore(14)
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            cases, repo_reader=reader
        )

        def construct(sid):
            slot = delivered[sid]["__delivered_slot__"]
            snapshots = {
                k: v["checkpoint"]
                for k, v in [("base", bases[sid]["__base_slot__"]), ("delivered", slot)]
            }

            def read(version, path, first, last):
                cp = snapshots[version]
                return reader.read_lines_at(
                    image_id=cp["image_id"],
                    head=cp["head"],
                    rel_path=path,
                    start_line=first,
                    end_line=last,
                )

            def search(version, pattern, prefix):
                cp = snapshots[version]
                return reader.search_at(
                    image_id=cp["image_id"],
                    head=cp["head"],
                    pattern=pattern,
                    path_prefix=prefix,
                )

            base = snapshots["base"]
            task = tasks[sid]
            dst = out / "cases" / sid
            evidence = read_json(args.index / f"{sid}.json")
            prior = []
            for prev in args.previous or []:
                frozen = read_json(prev / "cases" / sid / "frozen.json")
                for record in frozen["probes"]:
                    if record["delivered_slot"]["checkpoint"] != slot["checkpoint"]:
                        raise ValueError("prior probes on a different submission")
                    prior.append(record)
            options = {
                "case_id": sid,
                "issue_text": task["issue"],
                "submitted_patch": task["submitted_patch"],
                "patch_added_files": task["patch_added_files"],
                "pairs": pairs[sid],
                "delivered_slot": slot,
                "out_dir": dst / "agentic_construct",
                "read_repo_lines": read,
                "search_repo": search,
                "symbol_exists_in_base": lambda s: reader.symbol_exists_at(
                    image_id=base["image_id"], head=base["head"], symbol=s
                ),
                "file_exists_in_base": lambda f: reader.file_exists_at(
                    image_id=base["image_id"], head=base["head"], rel_path=f
                ),
                "exec_probe": lambda _cid, code, p: run_in_slot(
                    slot, "delivered", code, p, None, docker_sem=semaphore
                ),
                "chat_turn_fn": send,
                "max_tests": args.tests,
                "max_turns": args.turns,
                "historical_outputs": evidence["exit_codes"],
            }
            if args.local_edits:
                probes, stats = run_local_edits(previous=prior, **options)
            else:
                extra = revisit(prior, evidence=evidence) if args.previous else ""
                probes, _, stats = run_agentic_construct(
                    stage1_summary=extra, **options
                )
            write_json(
                dst / "frozen.json", {"case": sid, "probes": probes, "stats": stats}
            )
            return stats

        done = {}
        errors = {}
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs = {pool.submit(construct, s): s for s in cases}
            for job in as_completed(jobs):
                sid = jobs[job]
                try:
                    stats = job.result()
                except (httpx.HTTPError, json.JSONDecodeError) as exc:
                    errors[sid] = f"{type(exc).__name__} {str(exc)[:150]}"
                    write_json(
                        out / "cases" / sid / "error.json", {"error": errors[sid]}
                    )
                    print(sid, errors[sid], flush=True)
                    continue
                done[sid] = stats
                print(
                    len(done),
                    sid,
                    stats["admitted_count"],
                    stats["turns"],
                    stats["tokens_total"],
                    round(time.monotonic() - start),
                    flush=True,
                )
    write_json(
        out / "summary.json",
        {"cases": done, "errors": errors, "elapsed": time.monotonic() - start},
    )
    if errors:
        raise SystemExit("provider errors recorded")


if __name__ == "__main__":
    main()
