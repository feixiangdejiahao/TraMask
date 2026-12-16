"""Single-entry CLI for eval_harness: build-manifest, run, and report."""

from __future__ import annotations

import argparse
import os
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("MSWEA_COST_TRACKING", "ignore_errors")
os.environ.setdefault("MSWEA_CONFIGURED", "true")

from pathlib import Path

from eval_harness.docker_env import evaluate_nl2repobench_instance
from eval_harness.manifest import (
    build_manifest_from_nl2repobench,
    build_manifest_from_trials,
    load_manifest,
    load_methods_config,
    load_models_config,
    save_manifest_jsonl,
)
from eval_harness.methods import METHOD_REGISTRY
from eval_harness.reporting import generate_reports
from eval_harness.scheduler import ChannelScheduler
from eval_harness.schema import MethodResult, TaskInstance

HARNESS_ROOT = Path(__file__).resolve().parent
REPO_ROOT = HARNESS_ROOT.parent


def cmd_build_manifest(args: argparse.Namespace) -> None:
    if args.benchmark == "nl2repobench":
        if not args.runs_dir:
            raise ValueError("--runs-dir is required when --benchmark nl2repobench")
        instances = build_manifest_from_nl2repobench(
            model=args.model,
            tasks_dir=args.tasks_dir,
            runs_dir=args.runs_dir,
            limit=args.limit,
            only_failed=not args.include_resolved,
        )
    else:
        if not args.trials_json or not args.artifacts_root:
            raise ValueError("--trials-json and --artifacts-root are required for deepswe/roadmapbench")
        langs = {l.strip().lower() for l in args.languages.split(",") if l.strip()} if args.languages else None
        instances = build_manifest_from_trials(
            benchmark=args.benchmark,
            model=args.model,
            trials_json=args.trials_json,
            tasks_dir=args.tasks_dir,
            artifacts_root=args.artifacts_root,
            languages=langs,
            limit=args.limit,
        )
    if args.append and args.out.is_file():
        existing = load_manifest(args.out)
        existing_ids = {x.id for x in existing}
        instances = existing + [x for x in instances if x.id not in existing_ids]
    save_manifest_jsonl(instances, args.out)
    print(f"Saved {len(instances)} TaskInstance rows to {args.out}")


def cmd_run(args: argparse.Namespace) -> None:
    channels, models = load_models_config(args.models_config, args.dotenv)
    methods_cfg = load_methods_config(args.methods_config)
    instances = load_manifest(args.manifest)

    wanted_methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    for m in wanted_methods:
        if m not in METHOD_REGISTRY:
            raise ValueError(f"Unknown method '{m}'. Available: {sorted(METHOD_REGISTRY)}")

    wanted_models = {m.strip() for m in args.models.split(",") if m.strip()} if args.models else None
    wanted_benchmarks = {b.strip() for b in args.benchmarks.split(",") if b.strip()} if args.benchmarks else None

    filtered: list[TaskInstance] = []
    per_group: dict[tuple[str, str], int] = {}
    for inst in instances:
        if wanted_models and inst.model not in wanted_models:
            continue
        if wanted_benchmarks and inst.benchmark not in wanted_benchmarks:
            continue
        gk = (inst.benchmark, inst.model)
        if args.limit_per_group is not None and per_group.get(gk, 0) >= args.limit_per_group:
            continue
        per_group[gk] = per_group.get(gk, 0) + 1
        filtered.append(inst)

    # Interleave methods per task (so earlier benchmarks in manifest finish all methods first and load stays balanced)
    jobs = [(inst, method) for inst in filtered for method in wanted_methods]
    scheduler = ChannelScheduler(channels, models, args.out_dir, resume=args.resume, local_workers=args.local_workers)

    def _dispatch(inst: TaskInstance, method: str, art_dir: Path) -> MethodResult:
        mspec = models[inst.model]
        cspec = channels[mspec.channel]
        return METHOD_REGISTRY[method](inst, mspec, cspec, methods_cfg[method], art_dir)

    scheduler.run_all(jobs, _dispatch)
    rows, summary = generate_reports(args.out_dir)
    print(
        f"Reports written: {args.out_dir / 'REPORT.md'}, {args.out_dir / 'summary.csv'}, "
        f"{args.out_dir / 'report.html'}, {args.out_dir / 'report.zh.html'} "
        f"({len(rows)} rows, {len(summary)} summary groups)"
    )


def cmd_eval_nl2repo(args: argparse.Namespace) -> None:
    import concurrent.futures
    import json

    instances = [x for x in load_manifest(args.manifest) if x.benchmark == "nl2repobench"]
    if args.slugs:
        wanted = {s.strip() for s in args.slugs.split(",") if s.strip()}
        instances = [x for x in instances if x.slug in wanted]
    args.out_dir.mkdir(parents=True, exist_ok=True)

    def _run_one(inst: TaskInstance) -> dict:
        rdir = args.out_dir / inst.model / inst.slug
        rdir.mkdir(parents=True, exist_ok=True)
        res = evaluate_nl2repobench_instance(
            inst,
            timeout_s=args.timeout,
            install_network=args.install_network,
            proxy=args.proxy or None,
        )
        stdout = res.pop("stdout", "")
        (rdir / "eval_stdout.txt").write_text(stdout, encoding="utf-8")
        (rdir / "eval_result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
        return res

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        for res in ex.map(_run_one, instances):
            results.append(res)
            print(f"[{res['model']}] {res['task_id']}: resolved={res['resolved']} counts={res['counts']}", flush=True)
    passed = sum(1 for r in results if r["resolved"])
    print(f"NL2Repo-Bench eval done: {passed}/{len(results)} resolved")


def cmd_report(args: argparse.Namespace) -> None:
    rows, summary = generate_reports(args.out_dir, title_en=args.title, title_zh=args.title_zh)
    print(
        f"Generated REPORT.md, summary.csv, report.html & report.zh.html from {len(rows)} rows "
        f"({len(summary)} groups) in {args.out_dir}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m eval_harness", description="EviWeave & Baseline Evaluation Harness")
    sub = parser.add_subparsers(dest="command", required=True)

    p_bm = sub.add_parser("build-manifest", help="Build a reproducible JSONL task manifest from trials.json or NL2Repo-Bench runs")
    p_bm.add_argument("--benchmark", required=True, choices=["deepswe", "roadmapbench", "nl2repobench"])
    p_bm.add_argument("--model", required=True)
    p_bm.add_argument("--trials-json", type=Path, default=None)
    p_bm.add_argument("--tasks-dir", type=Path, required=True)
    p_bm.add_argument("--artifacts-root", type=Path, default=None)
    p_bm.add_argument("--runs-dir", type=Path, default=None)
    p_bm.add_argument("--languages", default="")
    p_bm.add_argument("--limit", type=int, default=None)
    p_bm.add_argument("--append", action="store_true")
    p_bm.add_argument("--include-resolved", action="store_true", help="Include resolved NL2Repo-Bench tasks (default: failed only)")
    p_bm.add_argument("--out", type=Path, required=True)
    p_bm.set_defaults(func=cmd_build_manifest)

    p_nl = sub.add_parser("eval-nl2repo", help="Evaluate or re-evaluate NL2Repo-Bench workspaces inside eval_harness")
    p_nl.add_argument("--manifest", type=Path, required=True)
    p_nl.add_argument("--out-dir", type=Path, required=True)
    p_nl.add_argument("--slugs", default="")
    p_nl.add_argument("--workers", type=int, default=4)
    p_nl.add_argument("--timeout", type=int, default=600)
    p_nl.add_argument("--install-network", default="none", help="Network for pip install phase (e.g. none or bridge)")
    p_nl.add_argument("--proxy", default="", help="Optional HTTP/HTTPS proxy for pip install phase when install-network != none")
    p_nl.set_defaults(func=cmd_eval_nl2repo)

    p_run = sub.add_parser("run", help="Run EviWeave and/or baselines across a manifest with channel-isolated pools")
    p_run.add_argument("--manifest", type=Path, required=True)
    p_run.add_argument("--out-dir", type=Path, required=True)
    p_run.add_argument("--methods", default="eviweave,testora_spec_oracle,traj_comb_prompt,llm_acts,coverup")
    p_run.add_argument("--models", default="")
    p_run.add_argument("--benchmarks", default="")
    p_run.add_argument("--limit-per-group", type=int, default=None)
    p_run.add_argument("--models-config", type=Path, default=HARNESS_ROOT / "configs/models.yaml")
    p_run.add_argument("--methods-config", type=Path, default=HARNESS_ROOT / "configs/methods.yaml")
    p_run.add_argument("--dotenv", type=Path, default=REPO_ROOT / ".env")
    p_run.add_argument("--resume", action="store_true")
    p_run.add_argument("--local-workers", type=int, default=None, help="Local Docker/CPU worker pool size (decoupled from API channel semaphores)")
    p_run.set_defaults(func=cmd_run)

    p_rep = sub.add_parser("report", help="Regenerate summary.csv, REPORT.md, report.html, and report.zh.html from results.jsonl")
    p_rep.add_argument("--out-dir", type=Path, required=True)
    p_rep.add_argument("--title", default="Post-Patch Combinatorial Testing Evaluation Report")
    p_rep.add_argument("--title-zh", default="补丁组合缺陷检测评测报告")
    p_rep.set_defaults(func=cmd_report)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
