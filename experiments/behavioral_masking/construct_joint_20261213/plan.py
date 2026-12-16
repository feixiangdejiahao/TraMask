"""Plan public contrasts from blind tasks, their checks and Top-K only."""

import argparse
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from eviweave import joint_contrast as joint
from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import axis_input
from eviweave.execution import BaseRepoReader
from eviweave.paired_transfer import pair_suggestions
from eviweave.transfer import malformed_uses
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_transfer_20261212.plan import (
    paired_inputs,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--checks", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=20)
    parser.add_argument("--effort", choices=("low", "none"), default="low")
    args = parser.parse_args()
    start = time.monotonic()
    out = args.out
    meta = {
        "model": llm.MODEL,
        "arm": "real",
        "method": "joint",
        "stages": ["trace", "factors", "design"],
        "cases": CASES,
        "checks": str(args.checks),
        "workers": args.workers,
        "effort": args.effort,
    }
    out.mkdir(parents=True)
    write_json(out / "plan.json", meta)
    for path in (Path(__file__), Path(joint.__file__), Path(llm.__file__)):
        shutil.copyfile(path, out / path.name)
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            CASES, repo_reader=reader
        )

        def inventory(sid):
            cp = bases[sid]["__base_slot__"]["checkpoint"]
            return reader.paths_at(image_id=cp["image_id"], head=cp["head"])

        with ThreadPoolExecutor(max_workers=10) as pool:
            paths = dict(zip(CASES, pool.map(inventory, CASES), strict=True))

    def one(sid):
        dst = out / "cases" / sid
        evidence = {
            "pairs": paired_inputs(pairs[sid], "real"),
            "checks": read_json(args.checks / (sid + ".json"))["text"],
        }
        write_json(
            dst / "checkpoint.json", delivered[sid]["__delivered_slot__"]["checkpoint"]
        )
        write_json(dst / "evidence.json", evidence)
        task = tasks[sid]
        stage = "trace"
        try:
            raw = llm.complete(
                joint.TRACE,
                redact(joint.trace_input(task, evidence)),
                dst / stage,
                root=ROOT,
                reasoning_effort="none",
                timeout=540,
            )
            if reason := malformed_uses(raw):
                return {"stage": stage, "reason": reason}
            uses = pair_suggestions(raw, evidence)
            stage = "factors"
            prompt, message = axis_input(task, paths[sid])
            dimensions = llm.complete(
                prompt,
                redact(message),
                dst / stage,
                root=ROOT,
                reasoning_effort=args.effort,
                timeout=540,
            )["selected"]
            factors = [d["contrast"] for d in dimensions]
            uses.extend(joint.hypotheses("Independent caller", factors))
            write_json(dst / "suggestions.json", uses)
            stage = "design"
            reply = llm.complete(
                joint.DESIGN,
                redact(joint.design_input(task, uses)),
                dst / stage,
                root=ROOT,
                reasoning_effort=args.effort,
                timeout=540,
            )
        except httpx.HTTPError as exc:
            return {"stage": stage, "reason": f"{type(exc).__name__} {str(exc)[:160]}"}
        except ValueError as exc:
            if not (dst / stage / "response.json").exists():
                raise
            return {"stage": stage, "reason": str(exc)[:200]}
        if not isinstance(reply.get("selected"), list) or not reply["selected"]:
            return {"stage": stage, "reason": "no experiment tables"}
        questions = joint.experiments(reply, evidence, uses)
        write_json(dst / "selection.json", questions)
        return None

    failures = {}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(one, sid): sid for sid in CASES}
        for n, future in enumerate(as_completed(jobs), 1):
            sid = jobs[future]
            if reason := future.result():
                failures[sid] = reason
                write_json(
                    out / "cases" / sid / "selection.json",
                    [
                        {"rank": k, "invalid": f"plan rejected: {reason}"}
                        for k in range(1, 11)
                    ],
                )
            print(n, sid, reason, round(time.monotonic() - start), flush=True)
    write_json(out / "plan.json", dict(meta, failures=failures))
    write_json(
        out / "summary.json",
        {"elapsed": time.monotonic() - start, "failures": failures},
    )


if __name__ == "__main__":
    main()
