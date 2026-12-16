#!/usr/bin/env python3
"""Pilot runner for Testora (ICSE 2026, official prompts from vendor/baselines/testora/repo)
and Agentic PBT (official hypo.md prompt + Hypothesis 6.168.5 from vendor/baselines/agentic_pbt)
powered by glm-5.3-flash at uniform DEFAULT reasoning effort.

Evaluates the 4 confirmed Python combination-gap failures from RoadmapBench & DeepSWE.
All Docker containers are tagged `--label eviweave_run=testora_pbt_pilot`.
"""

from __future__ import annotations

import argparse
import json
import os
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
import re
import shlex
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTORA_SRC = REPO_ROOT / "vendor/baselines/testora/repo/src"
AGENTIC_PBT_DIR = REPO_ROOT / "vendor/baselines/agentic_pbt"
HYPO_MD = AGENTIC_PBT_DIR / "repo/hypo.md"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "results/baselines/20261126_testora_pbt_pilot_n4_glm53_r01"

sys.path.insert(0, str(REPO_ROOT / "experiments/baselines"))
sys.path.insert(0, str(TESTORA_SRC))

import run_baseline_pilot as rbp  # noqa: E402
import run_strong_baselines_pilot as rsbp  # noqa: E402
from testora.prompts.RegressionTestGeneratorPromptV2 import RegressionTestGeneratorPromptV2  # noqa: E402
from testora.prompts.RegressionClassificationPromptV7 import RegressionClassificationPromptV7  # noqa: E402
from testora.prompts.UndefinedRefsFixingPrompt import UndefinedRefsFixingPrompt  # noqa: E402


def docker_start_tp(image: str, sleep_secs: int = 3600) -> str:
    cmd = [
        "docker", "run", "-d", "--rm",
        "--label", "eviweave_run=testora_pbt_pilot",
        "--network", "none",
        "-w", "/app",
        "-v", f"{AGENTIC_PBT_DIR / '.venv'}:/opt/pbt/.venv:ro",
        image, "sleep", str(sleep_secs),
    ]
    r = subprocess.run(cmd, check=True, text=True, capture_output=True)
    return r.stdout.strip()


def extract_modified_functions(patch_text: str) -> list[str]:
    """Extract modified Python function/method names from unified diff headers and added defs."""
    funcs: list[str] = []
    seen: set[str] = set()
    cur_file = ""
    for line in patch_text.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:].strip()
            continue
        if not cur_file.endswith(".py") or "/tests/" in f"/{cur_file}":
            continue
        m_hunk = re.search(r"@@.*@@\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", line)
        m_add = re.match(r"^\+\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)", line)
        name = (m_hunk or m_add).group(1) if (m_hunk or m_add) else None
        if name and not name.startswith("__"):
            qname = f"{cur_file[:-3].replace('/', '.')}.{name}"
            if qname not in seen:
                seen.add(qname)
                funcs.append(qname)
    return funcs[:15] or ["<modified_functions>"]


def _make_local_pr_stub(task: rbp.PilotTask, instruction: str, diff_text: str) -> Any:
    """Adapter satisfying Testora's RegressionClassificationPromptV7 `pr` interface locally."""
    title = instruction.splitlines()[0].lstrip("# ").strip() if instruction.strip() else task.slug
    user = SimpleNamespace(login="specification")
    github_pr = SimpleNamespace(
        title=title[:200],
        user=user,
        body=instruction[:6000],
        get_issue_comments=lambda: [],
        get_comments=lambda: [],
        get_commits=lambda: [],
    )
    return SimpleNamespace(
        github_pr=github_pr,
        get_full_diff=lambda: diff_text[:14000],
        get_filtered_diff=lambda: diff_text[:8000],
    )


def _parse_testora_json(raw: str) -> dict[str, Any]:
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return {"raw": raw[:1000], "parse_error": True}
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"raw": raw[:1000], "parse_error": True}


# ---------------------------------------------------------------------------
# Baseline A: Testora (ICSE 2026) — Differential Execution + NL Oracle Classifier
# ---------------------------------------------------------------------------

def run_testora(task: rbp.PilotTask, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")
    diff_excerpt = rbp.extract_patch_hunks(patch_text, task.target_src_files, max_chars=12000)
    futs = extract_modified_functions(patch_text)

    cid_base = docker_start_tp(task.image, sleep_secs=3600)
    cid_buggy = docker_start_tp(task.image, sleep_secs=3600)
    py_env = {"PYTHONPATH": "/app:/opt/pbt/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}

    try:
        rbp.apply_task_patch(cid_buggy, task)

        # Stage 1: Official Testora RegressionTestGeneratorPromptV2 (Config.py default: prompt v2, temp=1.0)
        gen_prompt_obj = RegressionTestGeneratorPromptV2(
            project_name=task.pkg_dir,
            fut_qualified_names=futs,
            diff=diff_excerpt,
        )
        raw_gen = rbp.llm_glm53(gen_prompt_obj.create_prompt(), temperature=1.0, tracker=tracker)
        (out_dir / "raw_generator_response.txt").write_text(raw_gen, encoding="utf-8")
        examples = gen_prompt_obj.parse_answer([raw_gen])

        # Stage 2: Execute every generated example on cid_base vs cid_buggy (with Config.py fix_undefined_refs=True)
        exec_rows: list[dict[str, Any]] = []
        diff_candidates: list[dict[str, Any]] = []
        n_fixed_undef = 0
        for idx, code in enumerate(examples, 1):
            ex_file = out_dir / f"example_{idx:02d}.py"
            ex_file.write_text(code, encoding="utf-8")
            rbp.docker_cp_to(cid_base, ex_file, f"/tmp/testora_ex_{idx:02d}.py")
            rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/testora_ex_{idx:02d}.py")

            r_old = rbp.docker_exec(cid_base, f"python3 /tmp/testora_ex_{idx:02d}.py", env=py_env, timeout=45)
            r_new = rbp.docker_exec(cid_buggy, f"python3 /tmp/testora_ex_{idx:02d}.py", env=py_env, timeout=45)

            # Official Testora Config.py default: fix_undefined_refs = True
            undef_names = sorted(set(re.findall(r"NameError: name '([^']+)' is not defined", r_old.stdout + "\n" + r_new.stdout)))
            if undef_names:
                fix_prompt_obj = UndefinedRefsFixingPrompt(code, undef_names)
                raw_fix = rbp.llm_glm53(fix_prompt_obj.create_prompt(), temperature=1.0, tracker=tracker)
                fixed_code = fix_prompt_obj.parse_answer(raw_fix)
                if fixed_code.strip():
                    code = fixed_code
                    n_fixed_undef += 1
                    ex_file.write_text(code, encoding="utf-8")
                    rbp.docker_cp_to(cid_base, ex_file, f"/tmp/testora_ex_{idx:02d}.py")
                    rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/testora_ex_{idx:02d}.py")
                    r_old = rbp.docker_exec(cid_base, f"python3 /tmp/testora_ex_{idx:02d}.py", env=py_env, timeout=45)
                    r_new = rbp.docker_exec(cid_buggy, f"python3 /tmp/testora_ex_{idx:02d}.py", env=py_env, timeout=45)

            old_out = f"[rc={r_old.returncode}]\n{r_old.stdout[:3000]}"
            new_out = f"[rc={r_new.returncode}]\n{r_new.stdout[:3000]}"
            differs = (r_old.returncode != r_new.returncode) or (r_old.stdout.strip() != r_new.stdout.strip())
            row = {
                "index": idx,
                "rc_old": r_old.returncode,
                "rc_new": r_new.returncode,
                "differs": differs,
                "old_output": old_out,
                "new_output": new_out,
                "code": code,
            }
            exec_rows.append(row)
            if differs:
                diff_candidates.append(row)

        # Stage 3: Official Testora RegressionClassificationPromptV7 (Config.py default: temp=1.0, all differing examples)
        pr_stub = _make_local_pr_stub(task, instruction, diff_excerpt)
        classifications: list[dict[str, Any]] = []
        flagged_bugs: list[dict[str, Any]] = []

        for row in diff_candidates:
            cls_prompt_obj = RegressionClassificationPromptV7(
                project_name=task.pkg_dir,
                pr=pr_stub,
                fut_qualified_names=futs,
                docstrings="(See specification and diff above.)",
                test_code=row["code"],
                old_output=row["old_output"],
                new_output=row["new_output"],
            )
            raw_cls = rbp.llm_glm53(cls_prompt_obj.create_prompt(), temperature=1.0, tracker=tracker)
            parsed = _parse_testora_json(raw_cls)
            a1 = str(parsed.get("answer1", "")).lower().strip()
            a2 = str(parsed.get("answer2", "")).lower().strip()
            a3 = str(parsed.get("answer3", "")).lower().strip()
            a4 = str(parsed.get("answer4", "")).lower().strip()
            a5 = str(parsed.get("answer5", "")).lower().strip()
            is_bug = (a1 == "noteworthy" and a2 == "deterministic" and a3 == "public" and a4 == "legal" and a5 == "unintended")
            crec = {
                "index": row["index"],
                "rc_old": row["rc_old"],
                "rc_new": row["rc_new"],
                "answers": {"a1": a1, "a2": a2, "a3": a3, "a4": a4, "a5": a5},
                "flagged_regression_bug": is_bug,
                "thoughts": str(parsed.get("thoughts", ""))[:1200],
                "old_output": row["old_output"][:800],
                "new_output": row["new_output"][:800],
            }
            classifications.append(crec)
            if is_bug:
                flagged_bugs.append(crec)

        (out_dir / "classifications.json").write_text(json.dumps(classifications, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        res = {
            "baseline": "testora",
            "duration_s": round(time.time() - t0, 2),
            "n_generated_examples": len(examples),
            "n_fixed_undefined_refs": n_fixed_undef,
            "n_differing_examples": len(diff_candidates),
            "n_classified": len(classifications),
            "n_flagged_bugs": len(flagged_bugs),
            "flagged_indices": [b["index"] for b in flagged_bugs],
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid_base)
        rbp.docker_rm(cid_buggy)


# ---------------------------------------------------------------------------
# Baseline B: Agentic PBT (official hypo.md + Hypothesis 6.168.5 in mini-swe-agent)
# ---------------------------------------------------------------------------

def run_agentic_pbt(task: rbp.PilotTask, out_dir: Path, step_limit: int = 0, wall_time_limit_seconds: int = 3600) -> dict[str, Any]:
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.exceptions import FormatError, InterruptAgentFlow

    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    hypo_system = HYPO_MD.read_text(encoding="utf-8")
    instruction = task.instruction_path.read_text(encoding="utf-8")

    env = DockerEnvironment(
        image=task.image,
        cwd="/app",
        env={"PYTHONPATH": "/app:/opt/pbt/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=90,
        container_timeout="2h",
        run_args=[
            "--rm",
            "--network", "none",
            "--label", "eviweave_run=testora_pbt_pilot",
            "-v", f"{AGENTIC_PBT_DIR / '.venv'}:/opt/pbt/.venv:ro",
        ],
    )
    try:
        cid = env.container_id
        rbp.apply_task_patch(cid, task)
        diff_before = rbp.docker_exec(cid, "git diff --stat").stdout

        user_task = (
            f"Target package: `{task.pkg_dir}`\n"
            f"Modified source files to hunt for bugs in: {', '.join(task.target_src_files)}\n"
            f"Candidate patch diff is at `/tmp/model.patch`.\n\n"
            f"## Feature Specification (Ground Truth Contract)\n{instruction[:12000]}\n\n"
            f"## Execution Rules\n"
            f"- `hypothesis` and `pytest` are pre-installed and importable via `python3 -m pytest`.\n"
            f"- Write your Hypothesis property-based tests to `/tmp/test_agentic_pbt.py` (within your first 5 steps, then iterate/expand) and run `python3 -m pytest -v /tmp/test_agentic_pbt.py`.\n"
            f"- Apply the bug triage rubric from your instructions. KEEP every failing property test that exposes a genuine specification violation (do NOT weaken assertions to match buggy code).\n"
            f"- Save any genuine bug report(s) to `/tmp/bug_report_*.md`.\n"
            f"- Do NOT modify any repository files under `/app`.\n"
            f"- When finished, issue `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`."
        )

        model = rsbp.Glm53MiniModel(tracker=tracker, timeout=600)
        agent = DefaultAgent(
            model=model,
            env=env,
            system_template=hypo_system,
            instance_template="{{task}}",
            step_limit=step_limit,
            cost_limit=0.0,
            wall_time_limit_seconds=wall_time_limit_seconds,
            max_consecutive_format_errors=3,
            output_path=out_dir / "agentic_pbt.trajectory.json",
        )
        agent._start_time = time.time()
        agent.messages = [
            {"role": "system", "content": hypo_system},
            {"role": "user", "content": user_task},
        ]

        while True:
            try:
                agent.step()
                agent.n_consecutive_format_errors = 0
            except FormatError as e:
                agent.n_consecutive_format_errors += 1
                if 0 < agent.config.max_consecutive_format_errors <= agent.n_consecutive_format_errors:
                    agent.add_messages(
                        *e.messages,
                        {"role": "exit", "content": "RepeatedFormatError", "extra": {"exit_status": "RepeatedFormatError", "submission": ""}},
                    )
                else:
                    agent.add_messages(*e.messages)
            except InterruptAgentFlow as e:
                agent.add_messages(*e.messages)
            finally:
                agent.save(agent.config.output_path)
            if agent.messages[-1].get("role") == "exit":
                break

        exit_info = agent.messages[-1].get("extra", {})
        diff_after = rbp.docker_exec(cid, "git diff --stat").stdout
        repo_modified = diff_after != diff_before
        if repo_modified:
            rbp.docker_exec(cid, "git checkout -- .")
            rbp.apply_task_patch(cid, task)

        # Copy test file and any bug reports out
        test_code = rbp.docker_exec(cid, "cat /tmp/test_agentic_pbt.py 2>/dev/null || true").stdout
        (out_dir / "test_agentic_pbt.py").write_text(test_code, encoding="utf-8")

        rep_list = rbp.docker_exec(cid, "ls /tmp/bug_report_*.md 2>/dev/null || true").stdout.splitlines()
        bug_reports: list[str] = []
        for rp_path in rep_list:
            rp_path = rp_path.strip()
            if not rp_path:
                continue
            name = Path(rp_path).name
            content = rbp.docker_exec(cid, f"cat {shlex.quote(rp_path)} 2>/dev/null || true").stdout
            (out_dir / name).write_text(content, encoding="utf-8")
            bug_reports.append(name)

        py_env = {"PYTHONPATH": "/app:/opt/pbt/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
        if test_code.strip():
            rp = rbp.docker_exec(cid, "python3 -m pytest -v /tmp/test_agentic_pbt.py", env=py_env, timeout=180)
            (out_dir / "pytest_on_buggy.txt").write_text(rp.stdout, encoding="utf-8")
            parsed = rbp.parse_pytest_counts(rp.stdout)
            rc = rp.returncode
        else:
            (out_dir / "pytest_on_buggy.txt").write_text("NO_TEST_FILE_GENERATED\n", encoding="utf-8")
            parsed = {"passed": 0, "failed": 0, "errors": 1, "skipped": 0, "failed_tests": []}
            rc = 5

        res = {
            "baseline": "agentic_pbt",
            "duration_s": round(time.time() - t0, 2),
            "steps": agent.n_calls,
            "exit_status": exit_info.get("exit_status"),
            "repo_modified_during_run": repo_modified,
            "test_bytes": len(test_code),
            "bug_reports": bug_reports,
            "pytest_on_buggy_rc": rc,
            "pytest_counts": parsed,
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        env.cleanup()


def run_task(task: rbp.PilotTask, out_root: Path, baselines: list[str], *, resume: bool = False) -> dict[str, Any]:
    task_out = out_root / task.slug
    task_out.mkdir(parents=True, exist_ok=True)
    print(f"[START] {task.slug} ({task.benchmark})", flush=True)
    runners = {
        "testora": lambda: run_testora(task, task_out / "testora"),
        "agentic_pbt": lambda: run_agentic_pbt(task, task_out / "agentic_pbt"),
    }
    results: dict[str, Any] = {"slug": task.slug, "benchmark": task.benchmark, "known_gap": task.known_gap}
    for name in baselines:
        sfile = task_out / name / "summary.json"
        if resume and sfile.is_file():
            existing = json.loads(sfile.read_text(encoding="utf-8"))
            if not existing.get("error"):
                results[name] = existing
                print(f"[RESUME] {task.slug}/{name} kept existing result", flush=True)
                continue
        try:
            r = runners[name]()
            results[name] = r
            print(f"[DONE] {task.slug}/{name} -> {json.dumps(r)}", flush=True)
        except Exception as exc:
            err_msg = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            results[name] = {"baseline": name, "error": err_msg, "traceback": traceback.format_exc()}
            print(f"[ERROR] {task.slug}/{name}: {err_msg}", flush=True)
    return results


def main() -> None:
    for pk in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ.pop(pk, None)
    parser = argparse.ArgumentParser(description="Run Testora + Agentic PBT pilot (default effort)")
    parser.add_argument("--tasks", default=",".join(rbp.PILOT_TASKS.keys()))
    parser.add_argument("--baselines", default="testora,agentic_pbt")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    target_slugs = [s.strip() for s in args.tasks.split(",") if s.strip()]
    baselines = [b.strip() for b in args.baselines.split(",") if b.strip()]
    tasks = [rbp.PILOT_TASKS[s] for s in target_slugs]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_id": args.output_dir.name,
        "started_at": rbp.utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "baselines": baselines,
        "tasks": [{"slug": t.slug, "benchmark": t.benchmark, "known_gap": t.known_gap} for t in tasks],
    }
    (args.output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(run_task, t, args.output_dir, baselines, resume=args.resume): t.slug for t in tasks}
        for fut in as_completed(futs):
            rows.append(fut.result())

    order = {s: i for i, s in enumerate(target_slugs)}
    rows.sort(key=lambda r: order.get(r["slug"], 999))
    summary = {
        "run_id": args.output_dir.name,
        "finished_at": rbp.utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "baselines": baselines,
        "n_tasks": len(rows),
        "tasks": rows,
    }
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"ALL_DONE output={args.output_dir / 'summary.json'}", flush=True)


if __name__ == "__main__":
    main()
