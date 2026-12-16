"""Intervene on evidence edges before producing the ten frozen questions."""

import argparse
import os
import random
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import axis_input
from eviweave.execution import BaseRepoReader
from eviweave.transfer import (
    design_input,
    evidence_table,
    grounded_uses,
    implementation_input,
    malformed_uses,
    selection,
    usage_input,
)
from eviweave.usage_projection import _excerpt
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_transfer_20261212.close_plan import (
    rejection,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs


def paired_inputs(pairs, arm):
    if arm in {"none", "unpaired"}:
        return []
    left = [_excerpt(p["A"]["text"], 2600) for p in pairs]
    right = [_excerpt(p["B"]["text"], 2600) for p in pairs]
    original = set(zip(left, right, strict=True))
    ids = list(range(len(pairs)))
    if arm == "shuffled":
        # Keep both marginal distributions. Avoid self-pairs and duplicates
        # before minimizing unchanged rows and accidental true pairs.
        def cost(order):
            joint = [(a, right[j]) for a, j in zip(left, order, strict=True)]
            return (
                sum(a == b for a, b in joint),
                len(joint) - len(set(joint)),
                sum(pair in original for pair in joint),
                sum(right[j] == right[i] for i, j in enumerate(order)),
            )

        rng = random.Random(20261212)
        ids = min((rng.sample(ids, len(ids)) for _ in range(1024)), key=cost)
    return [
        {"rank": p["rank"], "A": p["A"], "B": pairs[j]["B"], "b_rank": pairs[j]["rank"]}
        for p, j in zip(pairs, ids, strict=True)
    ]


def inputs(pairs, checks, arm):
    if arm == "none":
        return evidence_table([], [], "")
    fragments = [p[s] for p in pairs for s in "AB"]
    return evidence_table(fragments, paired_inputs(pairs, arm), checks)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--arm", choices=("real", "shuffled", "unpaired", "none"), required=True
    )
    parser.add_argument("--method", choices=("full", "merged", "lean"), default="lean")
    parser.add_argument("--checks", type=Path, required=True)
    parser.add_argument(
        "--share-uses", type=Path, help="Frozen plan with identical use requests"
    )
    parser.add_argument(
        "--share-factors", type=Path, help="Frozen plan with identical X requests"
    )
    parser.add_argument("--workers", type=int, default=32)
    args = parser.parse_args()
    stages = ["uses", "design"]
    if args.method != "lean":
        stages.insert(0, "factors")
    if args.method == "full":
        stages.insert(-1, "gates")
    shared = {"factors": args.share_factors, "uses": args.share_uses}
    start = time.monotonic()
    args.out.mkdir(parents=True)
    meta = {
        "model": llm.MODEL,
        "cases": CASES,
        "arm": args.arm,
        "method": args.method,
        "stages": stages,
        "checks": str(args.checks) if args.arm != "none" else None,
        "workers": args.workers,
    }
    write_json(args.out / "plan.json", meta)
    for path in (
        Path(__file__),
        ROOT / "src/eviweave/transfer.py",
        ROOT / "src/eviweave/contrast_design.py",
        ROOT / "src/eviweave/usage_projection.py",
    ):
        shutil.copyfile(path, args.out / path.name)
    with BaseRepoReader() as reader:
        tasks, original, slots, bases = load_blind_case_inputs(
            CASES, repo_reader=reader
        )
        if "factors" in stages:

            def inventory(sid):
                base = bases[sid]["__base_slot__"]["checkpoint"]
                return reader.paths_at(image_id=base["image_id"], head=base["head"])

            with ThreadPoolExecutor(max_workers=10) as pool:
                paths = dict(zip(CASES, pool.map(inventory, CASES), strict=True))

    def one(sid):
        task = tasks[sid]
        dst = args.out / "cases" / sid
        write_json(
            dst / "checkpoint.json", slots[sid]["__delivered_slot__"]["checkpoint"]
        )
        checks = (
            "" if args.arm == "none" else read_json(args.checks / f"{sid}.json")["text"]
        )
        evidence = inputs(original[sid], checks, args.arm)
        write_json(dst / "evidence.json", evidence)
        factors = []
        stage_output = {}
        for stage in stages:
            if stage == "factors":
                system, user = axis_input(task, paths[sid])
            elif stage == "uses":
                system, user = usage_input(task, evidence)
            elif stage == "design" and args.method == "full":
                system, user = design_input(
                    task, stage_output["uses"], factors, stage_output["gates"]
                )
            else:
                system, user = implementation_input(
                    task, stage_output["uses"], factors, merged=stage == "design"
                )
            user = redact(user)
            folder = dst / stage
            if shared.get(stage):
                frozen = shared[stage] / "cases" / sid / stage
                req = read_json(frozen / "request.json")
                if req["model"] != llm.MODEL or req["messages"] != [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ]:
                    raise ValueError(f"{sid}: {stage} request changed")
                folder.symlink_to(
                    os.path.relpath(frozen, dst), target_is_directory=True
                )
                if not (folder / "parsed.json").exists():
                    return {"stage": stage, "reason": rejection(folder)}
                reply = read_json(folder / "parsed.json")
            else:
                try:
                    reply = llm.complete(
                        system,
                        user,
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
            if stage == "factors":
                factors = [f["contrast"] for f in reply["selected"]]
            elif stage == "uses":
                if reason := malformed_uses(reply):
                    return {"stage": stage, "reason": reason}
                stage_output["uses"] = grounded_uses(reply, evidence)
                write_json(dst / "suggestions.json", stage_output["uses"])
            elif stage == "gates":
                stage_output["gates"] = reply["gates"]
            else:
                write_json(
                    dst / "selection.json",
                    selection(reply, evidence, stage_output["uses"]),
                )

    failures = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(one, s): s for s in CASES}
        for n, future in enumerate(as_completed(jobs), 1):
            s = jobs[future]
            failure = future.result()
            if failure:
                failures[s] = failure
            print(n, s, failure, round(time.monotonic() - start), flush=True)
    write_json(
        args.out / "summary.json",
        {"elapsed": time.monotonic() - start, "failures": failures},
    )


if __name__ == "__main__":
    main()
