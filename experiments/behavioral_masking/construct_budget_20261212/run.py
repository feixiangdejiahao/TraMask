"""One native attempt per ranked interaction. Freeze before separate evaluation."""

import argparse
import json
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import partial
from pathlib import Path

import httpx

from eviweave import (
    anchored_transfer,
    contrast_table,
    grounded,
    joint_contrast,
    linked_trace,
    observed_transfer,
    trajectory_suite,
    witness,
)
from eviweave.agentic_construct import run_agentic_construct
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import (
    consumer_sources,
    execution_focus,
    ground_contrast,
    located_contrast,
    projected_focus,
)
from eviweave.execution import BaseRepoReader
from eviweave.experiment_input import (
    PROGRAM,
    align_conditions,
    experiment_input,
    pair_writer_evidence,
    reuse_inputs,
    writer_evidence,
)
from eviweave.usage_projection import project_imports, project_uses
from experiments.behavioral_masking.construct_budget_20261212.index_checks import clean
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_cross_20261213.inputs import suite_task
from experiments.behavioral_masking.construct_projection_20261212.run import MODEL, send
from research.v6_host_graft_20261206.case_inputs import ROOT, load_blind_case_inputs
from research.v6_host_graft_20261206.exp_runtime import run_in_slot

TRIAL_PROGRAMS = {
    "contrast": contrast_table.PROGRAM,
    "interleave": contrast_table.PROGRAM,
    "linked": linked_trace.PROGRAM,
    "witness": witness.PROGRAM,
    "anchored": anchored_transfer.PROGRAM,
    "observed": observed_transfer.PROGRAM,
    "live": observed_transfer.LIVE_PROGRAM,
    "grounded": grounded.PROGRAM,
    "grounded_minimal": grounded.MINIMAL_PROGRAM,
    "grounded_reuse": grounded.REUSE_PROGRAM,
    "grounded_suite": trajectory_suite.PROGRAM,
    "grounded_challenge": grounded.CHALLENGE_PROGRAM,
    "grounded_transfer": grounded.TRANSFER_PROGRAM,
    "cross_a": observed_transfer.LIVE_PROGRAM,
    "cross_b": observed_transfer.LIVE_PROGRAM,
    "cross_c": observed_transfer.LIVE_PROGRAM,
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--ranked", type=Path, required=True)
    parser.add_argument("--checks", type=Path)
    parser.add_argument(
        "--model",
        help="Writer model. Defaults to the saved plan's model for --transfer, otherwise "
        + MODEL,
    )
    parser.add_argument(
        "--original-writer-order",
        action="store_true",
        help="Use the original section order for a saved grounded_reuse plan, still retrieving inputs in one batch.",
    )
    parser.add_argument(
        "--combinations",
        type=Path,
        help="Use current search outputs in DIR/<case>/ for grounded_minimal or grounded_reuse",
    )
    parser.add_argument(
        "--transfer",
        action="store_true",
        help="Use the evidence in the experiment plan",
    )
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--turns", type=int, default=6)
    parser.add_argument("--rebuild", nargs=2, metavar=("CASE", "COMMAND"))
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--project", action="store_true")
    parser.add_argument(
        "--paired",
        action="store_true",
        help="Use matched inputs without per-slot variations.",
    )
    parser.add_argument("--design", nargs=2, metavar=("STAGE", "ROOT"), action="append")
    parser.add_argument(
        "--online",
        type=Path,
        metavar="CHECKS",
        help="Plan and write within each task at default reasoning effort.",
    )
    parser.add_argument(
        "--linked",
        action="store_true",
        help="Use joint discovery anchored in static relationships.",
    )
    parser.add_argument(
        "--method",
        choices=(
            "contrast",
            "interleave",
            "anchored",
            "observed",
            "live",
            "grounded",
            "grounded_minimal",
            "grounded_reuse",
            "grounded_suite",
            "grounded_challenge",
            "grounded_transfer",
            "cross_a",
            "cross_b",
            "cross_c",
        ),
    )
    parser.add_argument(
        "--reuse-views",
        type=Path,
        metavar="RUN",
        help="Use the frozen discovery tables of a contrast run for interleave.",
    )
    parser.add_argument(
        "--unissued",
        nargs="+",
        choices=CASES,
        help="Run a previously planned submission with zero writer calls after an interrupted run.",
    )
    args = parser.parse_args()
    cohort = args.unissued or CASES
    if args.unissued:
        if args.online or not args.transfer or len(set(cohort)) != len(cohort):
            parser.error(
                "--unissued requires distinct cases and a precomputed transfer plan"
            )
        for sid in cohort:
            original = args.ranked.parent / "gen/cases" / sid / "agentic_construct"
            if (original / "exec").exists() or read_json(
                original / "selection.json"
            ) != read_json(args.ranked / "cases" / sid / "selection.json"):
                raise ValueError(
                    f"{sid}: the original selection was changed or generation already started"
                )

    if args.combinations and args.method not in {
        "grounded_minimal",
        "grounded_reuse",
        "grounded_suite",
    }:
        parser.error(
            "--combinations requires grounded_minimal, grounded_reuse or grounded_suite"
        )
    if args.method == "grounded_suite" and not args.combinations:
        parser.error("grounded_suite requires --combinations")
    if args.reuse_views and args.method != "interleave":
        parser.error("--reuse-views requires --method interleave")
    if args.method and args.linked:
        parser.error("choose either --linked or --method")
    if (args.method or args.linked) and not args.online:
        parser.error("--method and --linked require --online")
    if args.original_writer_order and (args.online or not args.transfer):
        parser.error("--original-writer-order requires a precomputed transfer plan")
    started = time.monotonic()
    trial = None
    if args.online:
        from experiments.behavioral_masking.construct_default_20261213.schedule import (
            Trial,
        )

        if not args.transfer:
            parser.error("--online requires --transfer")
        trial = Trial(
            started,
            args.ranked,
            args.online,
            method=args.method or ("linked" if args.linked else "witness"),
            model=args.model or MODEL,
            reuse_views=args.reuse_views,
            combinations=args.combinations,
        )
    design = read_json(args.ranked / "plan.json") if args.transfer else None
    method = design["method"] if args.transfer else None
    reuse = method == "grounded_reuse"
    suite = method == "grounded_suite"
    shared_prefix = reuse and not args.original_writer_order
    if args.original_writer_order and not reuse:
        parser.error("--original-writer-order requires a grounded_reuse plan")
    scheduled = method in TRIAL_PROGRAMS
    by_pair = (
        scheduled
        or method in {"joint", "r13_fixed", "r13_replan"}
        or bool(args.unissued)
    )
    program = TRIAL_PROGRAMS.get(method, PROGRAM)
    if args.unissued:
        program = (args.ranked.parent / "gen/program.txt").read_text()
    model = args.model or (design["model"] if args.transfer else MODEL)
    chat = trial.chat if trial else partial(send, model=model)
    if method == "joint":
        program = joint_contrast.PROGRAM
        chat = partial(send, model=model, reasoning_effort="none")
    if args.transfer:
        if args.paired or args.checks or args.design or not args.project:
            parser.error(
                "use --transfer --project --turns 2 and the plan's own evidence"
            )
        args.design = [("transfer", str(args.ranked))]
    elif args.checks is None:
        parser.error("--checks is required except in transfer mode")
    if args.project and (args.turns != 2 or args.prepare or not args.design):
        parser.error("use --project --turns 2 --design STAGE ROOT without --prepare")
    if args.paired and not args.project:
        parser.error("--paired requires --project")
    out = args.out
    out.mkdir(parents=True)
    if args.transfer:
        (out / "program.txt").write_text(program)
    write_json(
        out / "plan.json",
        {
            "model": model,
            "writer_order": "shared" if shared_prefix else "original",
            "cases": cohort,
            "workers": args.workers,
            "turns": 0 if suite else args.turns,
            "tests": 10,
            "prepare": args.prepare,
            "rebuild": args.rebuild,
            "ranked": str(args.ranked),
            "checks": str(args.checks) if args.checks else None,
            "transfer": design["arm"] if args.transfer else None,
            "project": args.project,
            "paired": args.paired,
            "design": [
                {"stage": name, "root": path} for name, path in args.design or []
            ],
        },
    )
    for path in [
        Path(__file__),
        Path(joint_contrast.__file__),
        ROOT / "src/eviweave/llm.py",
        ROOT / "src/eviweave/agentic_construct.py",
        ROOT / "src/eviweave/usage_projection.py",
        ROOT / "src/eviweave/experiment_input.py",
        ROOT / "src/eviweave/transfer.py",
        ROOT / "src/eviweave/probe.py",
        ROOT / "src/eviweave/contrast_design.py",
    ]:
        shutil.copyfile(path, out / path.name)
    semaphore = threading.Semaphore(16)
    portfolios = {sid: {} for sid in cohort}
    selections = {}
    activation = {}
    checks = {}
    prompts = {}
    errors = {}
    summary = {}
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            cohort, repo_reader=reader
        )
        if args.rebuild:
            case, command = args.rebuild
            delivered[case]["__delivered_slot__"]["build_commands"] = [command]
        if args.prepare or args.project:

            def inventory(sid):
                cp = bases[sid]["__base_slot__"]["checkpoint"]
                return reader.paths_at(image_id=cp["image_id"], head=cp["head"])

            paths = {}
            if not trial:
                with ThreadPoolExecutor(max_workers=10) as pool:
                    paths = dict(zip(cohort, pool.map(inventory, cohort), strict=True))

        def prepare(sid):
            src = args.ranked / "cases" / sid
            cp = delivered[sid]["__delivered_slot__"]["checkpoint"]
            assert read_json(src / "checkpoint.json") == cp
            selection = read_json(src / "selection.json")
            size = len(selection) if args.transfer else 10
            if not 1 <= size <= 10 or [e["rank"] for e in selection] != list(
                range(1, size + 1)
            ):
                raise ValueError(f"{sid}: invalid number or order of contrasts")
            selections[sid] = selection
            if args.transfer and not suite:
                gates = (
                    read_json(src / "gates/parsed.json")["gates"]
                    if "gates" in design["stages"]
                    and sid not in design.get("failures", {})
                    else []
                )
                activation[sid] = align_conditions(selection, gates)
                evidence = read_json(src / "evidence.json")
                checks[sid] = (
                    pair_writer_evidence(evidence)
                    if by_pair
                    else writer_evidence(tasks[sid]["issue"], evidence)
                )
            elif not args.transfer:
                checks[sid] = read_json(args.checks / f"{sid}.json")["text"]
            write_json(
                out / "cases" / sid / "agentic_construct/selection.json", selection
            )

        if not trial:
            for sid in cohort:
                prepare(sid)

        if args.project and not suite:

            def sources(sid):
                slot = delivered[sid]["__delivered_slot__"]
                cp = {
                    "delivered": slot["checkpoint"],
                    "base": bases[sid]["__base_slot__"]["checkpoint"],
                }

                def contents(version, path):
                    src = reader.read_blob_at(
                        image_id=cp[version]["image_id"],
                        head=cp[version]["head"],
                        rel_path=path,
                    )
                    return clean(src, script=False)

                def lookup(version, pattern):
                    return reader.search_at(
                        image_id=cp[version]["image_id"],
                        head=cp[version]["head"],
                        pattern=pattern,
                    )

                return consumer_sources(
                    tasks[sid],
                    []
                    if args.transfer and not by_pair
                    else [q for q in selections[sid] if "invalid" not in q],
                    slot["files"][0]["destination"],
                    contents,
                    lookup,
                )

            contexts = {}

            def prepare_context(sid):
                material = sources(sid)
                if reuse:
                    prompts[sid] = reuse_inputs(
                        selections[sid],
                        delivered[sid]["__delivered_slot__"]["files"][0]["destination"],
                        checks[sid],
                        material,
                        paths[sid],
                        activation[sid],
                        shared_prefix=shared_prefix,
                    )
                else:
                    contexts[sid] = material

            if not trial:
                with ThreadPoolExecutor(max_workers=10) as pool:
                    list(pool.map(prepare_context, cohort))

        def construct(sid, item, dest):
            if "invalid" in item:
                record = {
                    "case": sid,
                    "turns": 0,
                    "probe_attempts": [],
                    "plan_error": item["invalid"],
                }
                write_json(dest / "discovered_context.json", record)
                return [], record
            slot = delivered[sid]["__delivered_slot__"]
            if scheduled or method == "joint" or args.unissued:
                # Bound waiting on a generated program, including deadlocked
                # producers. The slot's native receipt records this limit.
                slot = dict(slot, timeout=min(60, slot["timeout"]))
            base = bases[sid]["__base_slot__"]["checkpoint"]
            snapshots = {"base": base, "delivered": slot["checkpoint"]}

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

            binding = None
            if suite:
                uses, focus = [], ""
            elif reuse:
                uses = []
                focus = prompts[sid][item["rank"]]
            elif args.transfer:
                uses = []
                focus = experiment_input(
                    item,
                    slot["files"][0]["destination"],
                    checks[sid],
                    contexts[sid],
                    paths[sid],
                    activation[sid][item["rank"]],
                    by_pair=by_pair,
                )
            else:
                locate = located_contrast if args.project else ground_contrast
                uses, setups = locate(item, pairs[sid], checks[sid])
                if args.prepare:
                    hints = project_imports(
                        slot["files"][0]["destination"],
                        paths[sid],
                        project_uses(uses, {}) + "\n" + setups,
                    )
                    setups += "\n\n" + hints[:4200]
                    binding = item["binding"]
                focus = (
                    projected_focus(
                        item,
                        slot["files"][0]["destination"],
                        uses,
                        setups,
                        contexts[sid],
                        paths[sid],
                        paired=args.paired,
                    )
                    if args.project
                    else execution_focus(item, setups)
                )
            # A hypothetical literal in a draft can contain an address. Keep
            # the public operation when removing the literal before sending.
            focus = re.sub(
                r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,}\b",
                "[use a synthetic email address]",
                focus,
            )
            t = tasks[sid]
            admitted, _, stats = run_agentic_construct(
                case_id=sid,
                issue_text=t["issue"],
                submitted_patch=t["submitted_patch"],
                patch_added_files=t["patch_added_files"],
                pairs=uses,
                delivered_slot=slot,
                out_dir=dest,
                read_repo_lines=read,
                search_repo=search,
                symbol_exists_in_base=lambda s: reader.symbol_exists_at(
                    image_id=base["image_id"], head=base["head"], symbol=s
                ),
                file_exists_in_base=lambda f: reader.file_exists_at(
                    image_id=base["image_id"], head=base["head"], rel_path=f
                ),
                exec_probe=lambda _cid, code, p: (
                    trial.execute(slot, code, p)
                    if trial
                    else run_in_slot(
                        slot, "delivered", code, p, None, docker_sem=semaphore
                    )
                ),
                chat_turn_fn=chat,
                read_delivered=lambda path: reader.read_blob_at(
                    image_id=slot["checkpoint"]["image_id"],
                    head=slot["checkpoint"]["head"],
                    rel_path=path,
                ),
                max_tests=1,
                max_turns=args.turns,
                stage1_summary=focus,
                assignment_rank=item["rank"],
                binding=binding,
                projected=args.project,
                experiment_prompt=program if args.transfer else "",
                prescribed_probe=item["probe"] if suite else None,
            )
            if stats["probe_runs"] > 1:
                raise ValueError(f"execution budget exceeded in {dest}")
            for r in admitted:
                r["slot_rank"] = item["rank"]
                r["exec_dir"] = f"{dest.name}/exec/{r['exec_dir']}"
            return admitted, stats

        def generate(pool, cases):
            jobs = {}
            for i in range(10):
                for sid in cases:
                    if i >= len(selections[sid]):
                        continue
                    dest = (
                        out
                        / "cases"
                        / sid
                        / "agentic_construct"
                        / "exec"
                        / f"slot_{i + 1:02d}"
                    )
                    jobs[pool.submit(construct, sid, selections[sid][i], dest)] = (
                        sid,
                        i,
                        dest,
                    )
            for n, job in enumerate(as_completed(jobs), 1):
                sid, i, dest = jobs[job]
                try:
                    admitted, stats = job.result()
                except (httpx.HTTPError, json.JSONDecodeError) as exc:
                    message = f"{type(exc).__name__} {str(exc)[:160]}"
                    errors[f"{sid}/{i + 1}"] = message
                    stats = {"error": message}
                    write_json(dest / "error.json", stats)
                    admitted = []
                results = portfolios[sid]
                results[i] = (admitted, stats)
                print(
                    n,
                    sid,
                    i + 1,
                    len(admitted),
                    round(time.monotonic() - started),
                    flush=True,
                )
                if len(results) == len(selections[sid]):
                    probes = [p for j in range(len(results)) for p in results[j][0]]
                    for rank, probe in enumerate(probes, 1):
                        probe["construct_rank"] = rank
                    summary[sid] = [results[j][1] for j in range(len(results))]
                    write_json(
                        out / "cases" / sid / "frozen.json",
                        {"case": sid, "probes": probes, "slots": summary[sid]},
                    )

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            if trial:

                def one(planners, sid, times):
                    paths[sid] = inventory(sid)
                    cp = delivered[sid]["__delivered_slot__"]["checkpoint"]
                    task = tasks[sid]
                    if suite:
                        task = suite_task(
                            task, bases[sid]["__base_slot__"]["checkpoint"], reader
                        )
                    trial.plan(
                        planners,
                        sid,
                        task,
                        pairs[sid],
                        cp,
                        paths[sid],
                        times,
                        destination=delivered[sid]["__delivered_slot__"]["files"][0][
                            "destination"
                        ],
                    )
                    times["planned"] = trial.now()
                    print(
                        "planned",
                        sid,
                        round(times["planned"] - times["start"], 2),
                        flush=True,
                    )
                    prepare(sid)
                    if not suite:
                        prepare_context(sid)
                    generate(pool, [sid])

                trial.dispatch(one)
            else:
                generate(pool, cohort)
    write_json(
        out / "summary.json",
        {"cases": summary, "errors": errors, "elapsed": time.monotonic() - started},
    )
    if trial:
        trial.finish(out)
    if errors:
        raise SystemExit("provider errors recorded")


if __name__ == "__main__":
    main()
