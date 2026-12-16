"""Check a fresh Grounded run before assigning any mechanism judgments."""

import argparse
import csv
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import eviweave
from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.execution import BaseRepoReader
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_budget_20261212.reviews import (
    portfolio_id,
)
from experiments.behavioral_masking.construct_cross_20261213.verify import observations
from experiments.behavioral_masking.construct_default_20261213.timing import measure
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    _observe,
)
from experiments.behavioral_masking.construct_projection_20261212.score import (
    CASES,
    collect,
)
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import prompt, sent
from experiments.behavioral_masking.construct_transfer_20261212.plan import (
    paired_inputs,
)
from research.v6_host_graft_20261206.case_inputs import (
    load_blind_case_inputs,
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.exp_runtime import read_slot_result


def check_stage(folder, expected, model):
    system, user = read_json(folder / "request.json")["messages"]
    instruction, message = expected
    if (system["content"], user["content"]) != (instruction, redact(message)):
        raise ValueError(f"{folder}: planning request differs from recorded evidence")
    reply = folder / "response.json"
    if reply.exists() and read_json(reply)["model"] != model:
        raise ValueError(f"{folder}: unexpected planning response model")


def check_suite_programs(case, selection, task, slot):
    """Bind every attempted D0 script, including rejected runs, to the single reply."""
    sid = case.name
    frozen = {p["slot_rank"]: p for p in read_json(case / "frozen.json")["probes"]}
    dest = slot["files"][0]["destination"]
    for item in selection:
        rank = item["rank"]
        folder = case / "agentic_construct/exec" / f"slot_{rank:02d}"
        context = read_json(folder / "discovered_context.json")
        attempts = context["probe_attempts"]
        if "invalid" in item:
            if attempts or context["plan_error"] != item["invalid"]:
                raise ValueError(f"{folder}: invalid design was changed or executed")
            continue
        if not attempts:
            if not context["submission_errors"]:
                raise ValueError(f"{folder}: no execution or static rejection")
            continue
        (attempt,) = attempts
        spec = item["probe"]
        wrapped = wrap_stage3_atomic_test(
            spec,
            slot_dest=dest,
            slot_cmd=slot["command"],
            patch_added_files=task["patch_added_files"],
            issue_text=task["issue"],
            check_submission=True,
        )
        script = folder / "exec" / attempt["exec_dir"] / "probe_run.txt"
        if (
            attempt["candidate_id"] != f"{sid}-S3_r{rank:02d}_{spec['test_id']}"
            or not wrapped["ok"]
            or script.read_bytes() != wrapped["code"].encode()
        ):
            raise ValueError(f"{folder}: executed program differs from design")
        if rank in frozen:
            probe = frozen[rank]
            if (
                probe["graft_arm_code"] != wrapped["code"]
                or probe["test_id"] != spec["test_id"]
                or probe["tested_interaction"] != spec["tested_interaction"]
                or probe["stage3_imports"] != spec["imports"]
                or probe["stage3_body"] != spec["body"]
            ):
                raise ValueError(f"{folder}: frozen program differs from design")


def check_design(run, plan, sid, task, pairs, planner, *, slot=None, base_paths=None):
    directory = run / "plan/cases" / sid
    evidence = read_json(directory / "evidence.json")
    if "combinations" in plan:
        from experiments.behavioral_masking.construct_cross_20261213.inputs import (
            combination_inputs,
        )

        expected = combination_inputs(
            sid,
            task["issue"],
            pairs,
            Path(plan["checks"]),
            Path(plan["combinations"]),
            plan["method"],
        )
        if evidence != expected:
            raise ValueError(f"{sid}: planning material differs from current search")
    elif evidence["cross"] != plan["method"] or evidence["pairs"] != paired_inputs(
        pairs, "real"
    ):
        raise ValueError(
            f"{sid}: planning material differs from the ranked pair cohort"
        )
    paths = []
    if plan["method"] == "grounded_paths":
        decisions = directory / "decisions"
        check_stage(decisions, planner.paths_input(task, evidence), plan["model"])
        if sid in plan["rejected_views"]:
            if not plan["rejected_views"][sid]["decisions"]:
                raise ValueError(f"{sid}: no reason for rejecting decision notes")
        else:
            paths = read_json(decisions / "parsed.json")["gates"]
        if evidence["paths"] != paths:
            raise ValueError(f"{sid}: path notes differ from the decision stage")
    design = directory / "design"
    suite = plan["method"] == "grounded_suite"
    if suite:
        destination = slot["files"][0]["destination"]
        check_stage(
            design,
            planner.design_input(task, evidence, destination, base_paths),
            plan["model"],
        )
    elif len(evidence["changes"]) < 10:
        check_stage(design, planner.design_input(task, evidence), plan["model"])

    selection = read_json(directory / "selection.json")
    fixed = [] if suite else planner.experiments({"selected": []}, evidence)
    if len(fixed) == 10:
        if selection != fixed:
            raise ValueError(f"{sid}: fixed comparisons changed")
    elif sid in plan["failures"]:
        reason = plan["failures"][sid]["reason"]
        if selection[:-1] != fixed[: len(selection) - 1] or selection[-1] != {
            "rank": len(selection),
            "invalid": reason,
        }:
            raise ValueError(f"{sid}: unexpected assignment after design failure")
    else:
        planned = planner.experiments(
            read_json(design / "parsed.json"), destination if suite else evidence
        )
        if plan["method"] == "grounded_challenge" and any(
            "invalid" not in item for item in planned[len(fixed) :]
        ):
            extra = directory / "challenge"
            check_stage(
                extra, planner.challenge_input(task, planned, evidence), plan["model"]
            )
            if sid in plan["rejected_views"]:
                if not plan["rejected_views"][sid]["challenge"]:
                    raise ValueError(
                        f"{sid}: missing reason for rejected input supplement"
                    )
            else:
                planned, reason = planner.add_inputs(
                    planned, evidence, read_json(extra / "parsed.json")
                )
                if reason:
                    raise ValueError(f"{sid}: {reason}")
        if planned != selection:
            raise ValueError(f"{sid}: selection differs from planned experiments")
    writer_selection = run / "gen/cases" / sid / "agentic_construct/selection.json"
    if read_json(writer_selection) != selection:
        raise ValueError(f"{sid}: writer selection differs from original plan")

    if suite:
        check_suite_programs(run / "gen/cases" / sid, selection, task, slot)
    writers = [] if suite else [item for item in selection if "invalid" not in item]
    program = planner.PROGRAM
    if plan["method"] == "grounded_challenge":
        program = planner.CHALLENGE_PROGRAM
    elif plan["method"] == "grounded_minimal":
        program = planner.MINIMAL_PROGRAM
    elif plan["method"] == "grounded_reuse":
        program = planner.REUSE_PROGRAM
    elif plan["method"] == "grounded_transfer":
        program = planner.TRANSFER_PROGRAM
    for item in writers:
        system, user = prompt(run, sid, item["rank"])
        _, uses, history, setup = planner.writer_context(item, evidence)
        copied = uses, history, setup, item["contrast"], item["change"], item["read"]
        if system["content"] != program or any(
            sent(text) not in user["content"] for text in copied if text
        ):
            raise ValueError(f"{sid}/{item['rank']}: writer missing bound materials")
    return {
        "writers": len(writers),
        "uncited": sum(not item["pair_ranks"] for item in writers),
        "pairs": len(evidence["pairs"]),
        "linked_pairs": len(evidence["relations"]),
        "fixed_changes": len(fixed),
        "lost_fixed_changes": sum(item not in writers for item in fixed),
        "history": len(evidence["check_blocks"]),
        "paths": len(paths),
        "multi_pair": sum(len(item["pair_ranks"]) > 1 for item in writers),
        "with_check": sum(bool(item["checks"]) for item in writers),
    }


def native_event(directory, side, checkpoint, event):
    """Re-read the native output, including exception, timeout and setup outcomes."""
    native = directory / f"native_{side}"
    if read_json(native / "plan.json")["checkpoint"] != checkpoint:
        raise ValueError(f"{native}: wrong checkpoint")
    result = read_slot_result(read_json(native / "result.json"))
    actual, status = _observe(result)
    if not typed_equal(actual, event[side + "_graft_ev"]):
        raise ValueError(f"{native}: reported event does not match execution")
    return status


def replay_rows(run, sid, events, history):
    root = run / "gen/cases" / sid
    source = root / "frozen.json"
    probes = read_json(source)["probes"]
    delivered = slot_for(sid, "delivered", history)["checkpoint"]
    reference = slot_for(sid, "reference", history)["checkpoint"]
    if read_json(run / "plan/cases" / sid / "checkpoint.json") != delivered:
        raise ValueError(f"{sid}: planning checkpoint differs from submission")
    for probe, event in zip(probes, events, strict=True):
        origin = root / "agentic_construct/exec" / probe["exec_dir"]
        replay = Path(event["receipt"]).parent
        d0 = native_event(origin, "delivered", delivered, probe)
        d = native_event(replay, "delivered", delivered, event)
        r = native_event(replay, "reference", reference, event)
        if (d0, d, r) != ("ok", event["delivered_status"], event["ref_status"]):
            raise ValueError(f"{sid}/{probe['slot_rank']}: mismatched execution status")
        yield {
            "case": sid,
            "rank": probe["construct_rank"],
            "slot_rank": probe["slot_rank"],
            "candidate_id": event["candidate_id"],
            "evidence_id": event["evidence_id"],
            "receipt": event["receipt"],
            "D0": d0,
            "D": d,
            "R": r,
            **observations(probe, event),
        }


def verify(run, out, planner, *, plan=None, interrupted=False):
    if plan is None:
        plan = read_json(run / "plan/plan.json")
    required = {
        "grounded_challenge": ["design", "challenge"],
        "grounded_minimal": ["design"],
        "grounded_reuse": ["design"],
        "grounded_suite": ["design"],
        "grounded_transfer": ["design"],
        "grounded": ["design"],
        "grounded_paths": ["decisions", "design"],
    }
    if (
        plan["cases"] != CASES
        or plan["stages"] != required[plan["method"]]
        or "reused_from" in plan
    ):
        raise ValueError("Expected 37 independent Grounded plans")
    # measure reads every outbound request, checks default effort and counts native
    # attempts including rejected probes. collect binds each replay to frozen code.
    if interrupted:
        from experiments.behavioral_masking.construct_binding_20261214.freeze_interrupted import (
            count_receipts,
        )

        timing, cases = count_receipts(run, plan)
    else:
        timing, cases = measure(run)
    events = collect(run / "gen", [run / "eval"])
    suite = plan["method"] == "grounded_suite"
    if suite and ("combinations" not in plan or timing["requests"]["gen"]):
        raise ValueError("Expected static combinations and no separate writer requests")
    inventories = {}
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            CASES, repo_reader=reader
        )
        if suite:
            from experiments.behavioral_masking.construct_cross_20261213.inputs import (
                suite_task,
            )

            def inventory(sid):
                cp = bases[sid]["__base_slot__"]["checkpoint"]
                tasks[sid] = suite_task(tasks[sid], cp, reader)
                return reader.paths_at(image_id=cp["image_id"], head=cp["head"])

            with ThreadPoolExecutor(max_workers=10) as pool:
                inventories = dict(zip(CASES, pool.map(inventory, CASES), strict=True))
    history, _ = load_evaluation_context()
    with (run / "reviews.tsv").open() as stream:
        review_rows = list(csv.DictReader(stream, delimiter="\t"))
    review_ids = [(r["case"], int(r["rank"]), r["evidence_id"]) for r in review_rows]
    probes, expected_ids = [], []
    for case in cases:
        sid = case["case"]
        case.update(
            check_design(
                run,
                plan,
                sid,
                tasks[sid],
                pairs[sid],
                planner,
                slot=delivered[sid]["__delivered_slot__"],
                base_paths=inventories.get(sid),
            )
        )
        expected = 0 if case["fixed_changes"] == 10 else len(plan["stages"])
        if (
            expected == 2
            and plan["method"] == "grounded_challenge"
            and (sid in plan["failures"] or case["writers"] == case["fixed_changes"])
        ):
            expected = 1
        if case["plan_requests"] != expected:
            raise ValueError(f"{sid}: unexpected number of planning requests")
        rows = list(replay_rows(run, sid, events[sid], history))
        case["stable_difference"] = sum(r["stable_raw_difference"] for r in rows)
        expected_ids.append((sid, 0, portfolio_id(run / "gen", sid, events[sid])))
        expected_ids.extend((sid, r["rank"], r["evidence_id"]) for r in rows)
        probes.extend(rows)
    if review_ids != expected_ids:
        raise ValueError("Manual review template does not match frozen evidence")
    cost = read_json(run / "cost/budget.json")
    summary = {
        "run": run.name,
        "method": plan["method"],
        "submissions": len(cases),
        "model": timing["model"],
        "default_effort": timing["effort_fields_absent"],
        "max_slots_per_case": max(c["slots"] for c in cases),
        "max_attempts_per_case": timing["max_attempts_per_case"],
        "plan_failures": plan["failures"],
        "rejected_views": plan.get("rejected_views", {}),
        "requests": timing["requests"],
        "materials": {
            k: sum(c[k] for c in cases)
            for k in (
                "pairs",
                "linked_pairs",
                "fixed_changes",
                "lost_fixed_changes",
                "history",
                "paths",
                "writers",
                "multi_pair",
                "uncited",
                "with_check",
            )
        },
        "peak": timing["peak"],
        "wall_s": timing["wall_s"],
        "mean_with_shared_s": timing["mean_with_shared_s"],
        "tokens": cost["usage"]["total_tokens"],
        "requests_without_usage": cost["requests_without_usage"],
        "slot_status": cost["slot_counts"],
        "attempts": timing["native_attempts"],
        "admitted": len(probes),
        "outcomes": {k: Counter(p[k] for p in probes) for k in ("D0", "D", "R")},
        "stable_difference_cases": sum(bool(c["stable_difference"]) for c in cases),
        "raw_difference_cases": len({p["case"] for p in probes if p["raw_difference"]}),
    }
    if interrupted:
        summary["interruption"] = read_json(run / "gen/summary.json")
    out.mkdir(parents=True)
    table(out / "cases.tsv", cases)
    table(out / "probes.tsv", probes)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--interrupted",
        action="store_true",
        help="Audit an explicit freeze_interrupted copy without timing estimates",
    )
    args = parser.parse_args()
    # Use the exact planner and excerpt code from the chosen run, even if the
    # workspace has since moved on. Never put bytecode in the frozen tree.
    sys.dont_write_bytecode = True
    frozen = args.run.resolve() / "plan"
    eviweave.__path__[:0] = [str(frozen), str(frozen.parent / "gen")]
    from eviweave import grounded, grounded_uses

    plan = read_json(frozen / "plan.json")
    if plan["method"] == "grounded_suite":
        from eviweave import trajectory_suite as planner
    else:
        planner = grounded

    if any(
        Path(m.__file__).parent != frozen for m in (grounded, grounded_uses, planner)
    ):
        raise ValueError("Missing frozen planner or fragment projection")
    verify(args.run, args.out, planner, plan=plan, interrupted=args.interrupted)
