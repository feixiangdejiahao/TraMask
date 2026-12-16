"""Two R13 replications with P0. Use only the blind, pre-execution archive."""

import argparse
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import related_evidence
from eviweave.execution import BaseRepoReader
from eviweave.paired_transfer import decision_input, pair_input, pair_suggestions
from eviweave.transfer import malformed_uses, selection
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_transfer_20261212.close_plan import (
    rejection,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs


def fixed_pairs(questions, archive):
    ranks = []
    for q in questions:
        operation = "\n".join(q[k] for k in ("contrast", "change", "read"))
        ordered, _ = related_evidence(
            dict(q, contrast=operation), archive["pairs"], archive["checks"]
        )
        ranks.append(ordered[0]["rank"])
    return ranks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--checks", type=Path, required=True)
    parser.add_argument("--mode", choices=("fixed", "replan"), required=True)
    parser.add_argument("--workers", type=int, default=18)
    args = parser.parse_args()
    start = time.monotonic()
    original = read_json(args.original / "plan.json")
    assert original["model"] == llm.MODEL and original["arm"] == "real"
    fixed = args.mode == "fixed"
    cases = original["cases"]
    meta = dict(
        original,
        method="r13_" + args.mode,
        workers=args.workers,
        original=str(args.original),
        writer_checks=str(args.checks),
    )
    if not fixed:
        meta["checks"] = str(args.checks)
    args.out.mkdir(parents=True)
    for path in (
        Path(__file__),
        ROOT / "src/eviweave/paired_transfer.py",
        ROOT / "src/eviweave/transfer.py",
        ROOT / "src/eviweave/usage_projection.py",
    ):
        shutil.copyfile(path, args.out / path.name)
    with BaseRepoReader() as reader:
        tasks, pairs, slots, _ = load_blind_case_inputs(cases, repo_reader=reader)
    prompts = {}
    for sid in cases:
        src = args.original / "cases" / sid
        dst = args.out / "cases" / sid
        old = read_json(src / "evidence.json")
        assert (
            read_json(src / "checkpoint.json")
            == slots[sid]["__delivered_slot__"]["checkpoint"]
        )
        assert old["pairs"] == [
            {"rank": p["rank"], "A": p["A"], "B": p["B"], "b_rank": p["rank"]}
            for p in pairs[sid]
        ]
        request = read_json(src / "uses/request.json")
        assert redact(pair_input(tasks[sid], old)) == request["messages"][1]["content"]
        for stage in ("uses", "gates", "design"):
            text = read_json(src / stage / "request.json")["messages"][0]["content"]
            prompts.setdefault(stage, text)
            assert prompts[stage] == text
        dst.mkdir(parents=True)
        shared = ["checkpoint.json", "factors"]
        evidence = dict(old, checks=read_json(args.checks / (sid + ".json"))["text"])
        if fixed:
            shared.extend(["uses", "gates", "design", "selection.json"])
            evidence["fixed_pairs"] = fixed_pairs(
                read_json(src / "selection.json"), old
            )
        for name in shared:
            (dst / name).symlink_to(os.path.relpath(src / name, dst))
        write_json(dst / "evidence.json", evidence)
    write_json(args.out / "plan.json", meta)

    def one(sid):
        dst = args.out / "cases" / sid
        task = tasks[sid]
        evidence = read_json(dst / "evidence.json")
        factors = [
            r["contrast"] for r in read_json(dst / "factors/parsed.json")["selected"]
        ]
        message = pair_input(task, evidence)
        for stage in ("uses", "gates", "design"):
            folder = dst / stage
            try:
                reply = llm.complete(
                    prompts[stage],
                    redact(message),
                    folder,
                    root=ROOT,
                    timeout=540,
                    thinking=False,
                    reasoning_effort="low",
                )
            except ValueError:
                if not (folder / "response.json").exists():
                    raise
                return {"stage": stage, "reason": rejection(folder)}
            if stage == "uses":
                if reason := malformed_uses(reply):
                    return {"stage": stage, "reason": reason}
                uses = pair_suggestions(reply, evidence)
                write_json(dst / "suggestions.json", uses)
                message = decision_input(task, factors, uses)
            elif stage == "gates":
                message = decision_input(task, factors, uses, gates=reply["gates"])
            else:
                write_json(
                    dst / "selection.json",
                    selection(reply, evidence, uses, by_pair=True),
                )

    failures = {}
    if not fixed:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs = {pool.submit(one, sid): sid for sid in cases}
            for n, future in enumerate(as_completed(jobs), 1):
                sid = jobs[future]
                reason = future.result()
                if reason:
                    failures[sid] = reason
                    write_json(
                        args.out / "cases" / sid / "selection.json",
                        [
                            {"rank": i, "invalid": f"plan rejected: {reason}"}
                            for i in range(1, 11)
                        ],
                    )
                print(n, sid, reason, round(time.monotonic() - start), flush=True)
    write_json(args.out / "plan.json", dict(meta, failures=failures))
    write_json(
        args.out / "summary.json",
        {"elapsed": time.monotonic() - start, "failures": failures},
    )


if __name__ == "__main__":
    main()
