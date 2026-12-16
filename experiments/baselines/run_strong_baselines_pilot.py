#!/usr/bin/env python3
"""Strong-baseline pilot runner (glm-5.3-flash, uniform DEFAULT reasoning effort)
evaluating:
  1. vanilla_comb_agent: Vanilla natural-language ReAct agent asked to find
     combination gaps and write combinatorial pytest tests on c_buggy.
  2. llm_acts_repaired: Grounded NIST ACTS 3.2 (2-wise IPOG) + repo test idioms
     + bounded (<=2 rounds) non-assertion error repair loop.
  3. e_otter_patch_aware: Patch-aware e-Otter++ (5 heterogeneous variants +
     Algorithm 1 Critic/Repair + standalone top-level test enforcement).

CoverUp (FSE 2025, default effort) is retained as a coverage-only diagnostic
reference from r01 without re-running.

All Docker containers are tagged `--label eviweave_run=strong_baseline_pilot`.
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
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "experiments/baselines"))
sys.path.insert(0, str(REPO_ROOT / "vendor/baselines/e_otter_plus"))

import e_otter_lite as eol  # noqa: E402
import run_baseline_pilot as rbp  # noqa: E402

R01_DIR = REPO_ROOT / "results/baselines/20261125_combination_gap_pilot_n4_glm53_r01"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "results/baselines/20261125_strong_baselines_pilot_n4_glm53_r02"

# Closest existing repo test files to ground API & fixture idioms
EXISTING_TEST_FILES: dict[str, tuple[str, ...]] = {
    "opt-4.6.0-roadmap": ("tests/gp_tests/test_gp.py", "tests/gp_tests/test_batched_lbfgsb.py"),
    "fal-4.1.0-roadmap": ("tests/test_static.py", "tests/test_routing.py"),
    "httpx-streaming-json-iteration": ("tests/models/test_responses.py",),
    "bandit-structured-nosec-directives": ("tests/unit/core/test_nosec.py", "tests/functional/test_functional.py"),
}

# Original ATIF-v1.7 trajectories (for mini-swe-agent pre-submission continuation)
TRAJECTORY_PATHS: dict[str, Path] = {
    "opt-4.6.0-roadmap": REPO_ROOT
    / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/trial-artifacts/opt-4.6.0-roadmap__1QEImjB/agent/trajectory.json",
    "fal-4.1.0-roadmap": REPO_ROOT
    / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/trial-artifacts/fal-4.1.0-roadmap__nmBZzS4/agent/trajectory.json",
    "httpx-streaming-json-iteration": REPO_ROOT
    / "results/benchmark_datasets/deepswe_replay_inputs_20261025/httpx-streaming-json-iteration__asmX2Cz/trajectory.json",
    "bandit-structured-nosec-directives": REPO_ROOT
    / "results/benchmark_datasets/deepswe_replay_inputs_20261025/bandit-structured-nosec-directiv__odr6xHL/trajectory.json",
}


def docker_start_strong(image: str, sleep_secs: int = 3600) -> str:
    cmd = [
        "docker", "run", "-d", "--rm",
        "--label", "eviweave_run=strong_baseline_pilot",
        "--network", "none",
        "-w", "/app",
        "-v", f"{rbp.COVERUP_ROOT}:/opt/coverup:ro",
        image, "sleep", str(sleep_secs),
    ]
    r = subprocess.run(cmd, check=True, text=True, capture_output=True)
    return r.stdout.strip()


def record_usage(tracker: rbp.TokenTracker, usage: Any) -> None:
    tracker.calls += 1
    if usage is None:
        tracker.estimated_calls += 1
        return
    tracker.prompt_tokens += int(getattr(usage, "prompt_tokens", 0) or 0)
    tracker.completion_tokens += int(getattr(usage, "completion_tokens", 0) or 0)
    details = getattr(usage, "completion_tokens_details", None)
    if details is not None:
        tracker.reasoning_tokens += int(getattr(details, "reasoning_tokens", 0) or 0)


# ---------------------------------------------------------------------------
# Baseline 1: Vanilla mini-swe-agent Trajectory Continuation
# ---------------------------------------------------------------------------

_MINISWE_APPEND_PROMPT = """Hold on — before submitting your final output, please carefully audit your implementation for potential **combination gaps** and write combinatorial tests to fill them.

Specifically:
1. Review the specification and all changes you just made to identify **combination gaps** — multi-factor interactions across input options, modes, boundary shapes, error/exception paths, nesting/indentation, or state transitions that existing tests have not covered.
2. Write a comprehensive, self-contained combinatorial `pytest` test suite to `/tmp/test_vanilla_comb.py` covering these multi-factor interactions.
3. Run `python3 -m pytest -v /tmp/test_vanilla_comb.py` to verify there are no test-side syntax, import, API, or fixture errors.

CRITICAL RULES:
- Base EVERY assertion strictly on the **specification**, NOT on your current implementation's behavior.
- **Do NOT modify any repository source files under `/app`** — this is a pure test-augmentation check on your current patch. Write ONLY to `/tmp/test_vanilla_comb.py`.
- If a test FAILS because your current patch actually violates the specification, **KEEP that failing test** (do NOT weaken the assertion or edit `/app` to hide it!).
- When `/tmp/test_vanilla_comb.py` is complete and verified, finish by running `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""

_MSWEA_OBS_TEMPLATE = """{% if output.returncode == 0 %}{{ output.output }}{% else %}[exit_code={{ output.returncode }}]
{{ output.output }}{% endif %}"""

_MSWEA_FORMAT_ERR_TEMPLATE = """Format error: {{ error }}
Please respond with reasoning text and at least one `bash` tool call."""


def load_atif_pre_submission_messages(traj_path: Path, max_chars: int = 340_000) -> tuple[list[dict[str, Any]], int, int]:
    """Reconstruct OpenAI chat messages from an ATIF-v1.7 trajectory right before submission."""
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    steps = list(data.get("steps") or [])
    if not steps:
        raise RuntimeError(f"Empty ATIF steps in {traj_path}")

    # Drop the final submission step (echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT)
    last_tcs = steps[-1].get("tool_calls") or []
    if any("COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in json.dumps(tc.get("arguments") or "") for tc in last_tcs):
        steps = steps[:-1]

    header_msgs: list[dict[str, Any]] = []
    turn_groups: list[list[dict[str, Any]]] = []

    for s in steps:
        src = s.get("source")
        if src == "system":
            header_msgs.append({"role": "system", "content": str(s.get("message") or "")})
        elif src == "user":
            header_msgs.append({"role": "user", "content": str(s.get("message") or "")})
        elif src == "agent":
            tcs = s.get("tool_calls") or []
            obs_results = ((s.get("observation") or {}).get("results") or [])
            if tcs:
                oa_tcs = []
                for idx, tc in enumerate(tcs):
                    tc_id = str(tc.get("tool_call_id") or f"hist_call_{s.get('step_id')}_{idx}")
                    args_obj = tc.get("arguments")
                    args_str = args_obj if isinstance(args_obj, str) else json.dumps(args_obj or {})
                    oa_tcs.append({
                        "id": tc_id,
                        "type": "function",
                        "function": {"name": str(tc.get("function_name") or "bash"), "arguments": args_str},
                    })
                group: list[dict[str, Any]] = [{
                    "role": "assistant",
                    "content": str(s.get("message") or ""),
                    "tool_calls": oa_tcs,
                }]
                obs_by_id = {str(r.get("source_call_id") or ""): str(r.get("content") or "") for r in obs_results}
                for idx, oa_tc in enumerate(oa_tcs):
                    tc_id = oa_tc["id"]
                    obs_txt = obs_by_id.get(tc_id)
                    if obs_txt is None and idx < len(obs_results):
                        obs_txt = str(obs_results[idx].get("content") or "")
                    obs_txt = obs_txt or ""
                    if len(obs_txt) > 8000:
                        obs_txt = obs_txt[:3500] + "\n...[truncated]...\n" + obs_txt[-3500:]
                    group.append({"role": "tool", "tool_call_id": tc_id, "content": obs_txt})
                turn_groups.append(group)
            elif s.get("message"):
                turn_groups.append([{"role": "assistant", "content": str(s.get("message"))}])

    def _group_chars(g: list[dict[str, Any]]) -> int:
        return sum(len(json.dumps(m, ensure_ascii=False)) for m in g)

    header_chars = _group_chars(header_msgs)
    budget = max(40_000, max_chars - header_chars)
    kept_rev: list[list[dict[str, Any]]] = []
    used = 0
    for g in reversed(turn_groups):
        gc = _group_chars(g)
        if used + gc > budget and kept_rev:
            break
        kept_rev.append(g)
        used += gc
    kept = list(reversed(kept_rev))

    msgs = list(header_msgs)
    if len(kept) < len(turn_groups):
        msgs.append({
            "role": "user",
            "content": (
                f"[Note: {len(turn_groups) - len(kept)} earlier intermediate steps were omitted to fit context. "
                "All your edits are already applied in /app and the most recent steps follow.]"
            ),
        })
    for g in kept:
        msgs.extend(g)
    return msgs, len(turn_groups), len(kept)


class Glm53MiniModel:
    """Minimal mini-swe-agent 2.4.6 model adapter using native openai.OpenAI at DEFAULT effort."""

    def __init__(self, tracker: rbp.TokenTracker, timeout: int = 600) -> None:
        import openai
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL

        api_key, api_base = rbp.load_glm_creds()
        self.client = openai.OpenAI(api_key=api_key, base_url=api_base, timeout=timeout)
        self.tracker = tracker
        self.bash_tool = BASH_TOOL
        self.cost = 0.0
        self.n_calls = 0

    def _clean_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role not in ("system", "user", "assistant", "tool"):
                continue
            item: dict[str, Any] = {"role": role, "content": m.get("content") or ""}
            if role == "assistant" and m.get("tool_calls"):
                item["tool_calls"] = m["tool_calls"]
            if role == "tool" and m.get("tool_call_id"):
                item["tool_call_id"] = m["tool_call_id"]
            cleaned.append(item)
        return cleaned

    def query(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        from minisweagent.models.utils.actions_toolcall import parse_toolcall_actions

        resp = self.client.chat.completions.create(
            model="glm-5.3-flash",
            messages=self._clean_messages(messages),
            tools=[self.bash_tool],
            temperature=0.0,
            max_tokens=16384,
        )
        self.n_calls += 1
        record_usage(self.tracker, resp.usage)
        msg = resp.choices[0].message
        finish_reason = resp.choices[0].finish_reason
        actions = parse_toolcall_actions(
            msg.tool_calls or [],
            format_error_template=_MSWEA_FORMAT_ERR_TEMPLATE,
            template_kwargs={"finish_reason": finish_reason},
        )
        out: dict[str, Any] = {
            "role": "assistant",
            "content": msg.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in (msg.tool_calls or [])
            ],
            "extra": {"actions": actions, "cost": 0.0, "finish_reason": finish_reason},
        }
        return out

    def format_message(self, **kwargs: Any) -> dict[str, Any]:
        return dict(kwargs)

    def format_observation_messages(
        self, message: dict[str, Any], outputs: list[dict[str, Any]], template_vars: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

        trimmed_outputs = []
        for o in outputs:
            txt = str(o.get("output") or "")
            if len(txt) > 8000:
                txt = txt[:3500] + "\n...[truncated]...\n" + txt[-3500:]
            trimmed_outputs.append({**o, "output": txt})
        return format_toolcall_observation_messages(
            actions=message.get("extra", {}).get("actions", []),
            outputs=trimmed_outputs,
            observation_template=_MSWEA_OBS_TEMPLATE,
            template_vars=template_vars or {},
        )

    def serialize(self) -> dict[str, Any]:
        return {"model_name": "glm-5.3-flash", "reasoning_effort": "default", "n_calls": self.n_calls}

    def get_template_vars(self) -> dict[str, Any]:
        return {"n_model_calls": self.n_calls, "model_cost": self.cost}


def run_vanilla_miniswe_continue(task: rbp.PilotTask, out_dir: Path, step_limit: int = 20) -> dict[str, Any]:
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.exceptions import FormatError, InterruptAgentFlow

    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    traj_path = TRAJECTORY_PATHS[task.slug]
    history_msgs, total_hist_turns, kept_hist_turns = load_atif_pre_submission_messages(traj_path)

    env = DockerEnvironment(
        image=task.image,
        cwd="/app",
        env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=90,
        container_timeout="2h",
        run_args=[
            "--rm",
            "--network", "none",
            "--label", "eviweave_run=strong_baseline_pilot",
            "-v", f"{rbp.COVERUP_ROOT}:/opt/coverup:ro",
        ],
    )
    try:
        cid = env.container_id
        rbp.apply_task_patch(cid, task)
        diff_before = rbp.docker_exec(cid, "git diff --stat").stdout

        model = Glm53MiniModel(tracker=tracker, timeout=600)
        agent = DefaultAgent(
            model=model,
            env=env,
            system_template="You are a helpful assistant that can interact with a computer.",
            instance_template="{{task}}",
            step_limit=step_limit,
            cost_limit=0.0,
            wall_time_limit_seconds=1200,
            max_consecutive_format_errors=3,
            output_path=out_dir / "miniswe_continuation.trajectory.json",
        )
        agent._start_time = time.time()
        agent.messages = list(history_msgs)
        agent.add_messages({"role": "user", "content": _MINISWE_APPEND_PROMPT})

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

        # Restore original c_buggy patch cleanly if the agent accidentally touched /app
        if repo_modified:
            rbp.docker_exec(cid, "git checkout -- .")
            rbp.apply_task_patch(cid, task)

        r_cat = rbp.docker_exec(cid, "cat /tmp/test_vanilla_comb.py 2>/dev/null || true")
        test_code = r_cat.stdout
        (out_dir / "test_vanilla_comb.py").write_text(test_code, encoding="utf-8")

        py_env = {"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
        if test_code.strip():
            rp = rbp.docker_exec(cid, "python3 -m pytest -v /tmp/test_vanilla_comb.py", env=py_env, timeout=120)
            (out_dir / "pytest_on_buggy.txt").write_text(rp.stdout, encoding="utf-8")
            parsed = rbp.parse_pytest_counts(rp.stdout)
            rc = rp.returncode
        else:
            (out_dir / "pytest_on_buggy.txt").write_text("NO_TEST_FILE_GENERATED\n", encoding="utf-8")
            parsed = {"passed": 0, "failed": 0, "errors": 1, "skipped": 0, "failed_tests": []}
            rc = 5

        res = {
            "baseline": "vanilla_miniswe_continue",
            "duration_s": round(time.time() - t0, 2),
            "history_turns_total": total_hist_turns,
            "history_turns_kept": kept_hist_turns,
            "new_steps": agent.n_calls,
            "exit_status": exit_info.get("exit_status"),
            "repo_modified_during_run": repo_modified,
            "test_bytes": len(test_code),
            "pytest_on_buggy_rc": rc,
            "pytest_counts": parsed,
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        env.cleanup()


# ---------------------------------------------------------------------------
# Baseline 2: Grounded & Execution-Repaired LLM+ACTS
# ---------------------------------------------------------------------------

_ACTS_GROUNDED_TEST_PROMPT = """You are an expert Python test engineer instantiating a NIST ACTS 2-wise combinatorial covering array into an executable `pytest` test module.

## Task Specification (Ground Truth Oracle)
{instruction}

## Modified Source Context (post-patch, for exact signatures & imports)
{source_ctx}

## Existing Repository Test Excerpts (CRITICAL: follow these exact imports, fixtures, and helper idioms!)
{test_ctx}

## NIST ACTS 3.2 Covering Array (2-wise IPOG)
{csv_text}

## Requirements
1. Write a single self-contained pytest file testing EVERY row of the covering array above (use `@pytest.mark.parametrize` or one function per row).
2. Ground EVERY assertion strictly in the **Task Specification** (NOT the candidate implementation).
3. Follow the exact imports, fixtures, and helper patterns shown in the Existing Repository Test Excerpts so there are NO import, API, or fixture errors.
4. Keep every test function as a standalone top-level `def test_...():` function (no `self` parameter).
5. Output ONLY valid Python code inside a single ```python ... ``` block.
"""

_ACTS_REPAIR_PROMPT = """The generated pytest file for our NIST ACTS 2-wise covering array hit **test-side setup/syntax/API errors** when executed with `pytest`.

## Current Test File
```python
{test_code}
```

## Pytest Output (showing errors)
```
{pytest_out}
```

## Existing Repository Test Excerpts (for reference on real APIs/fixtures)
{test_ctx}

## CRITICAL REPAIR RULES
1. Fix ONLY test-side setup, syntax, import, fixture, or library-API usage errors (`SyntaxError`, `ImportError`, `AttributeError`, `TypeError`, `NameError`, missing fixture, wrong route/client helper).
2. **NEVER weaken, relax, or remove any specification-based `AssertionError`!** If a test failed with `AssertionError` because the candidate implementation violates the specification, KEEP that test and assertion intact.
3. Return the complete corrected Python file inside a single ```python ... ``` block.
"""

_SETUP_ERROR_RE = re.compile(
    r"(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|AttributeError|TypeError|NameError|fixture '[^']+' not found|ERROR collecting)"
)


def run_llm_acts_repaired(task: rbp.PilotTask, out_dir: Path, max_repairs: int = 2) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")
    diff_excerpt = rbp.extract_patch_hunks(patch_text, task.target_src_files)

    cid = docker_start_strong(task.image, sleep_secs=3600)
    env = {"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        rbp.apply_task_patch(cid, task)

        # Read modified source context + existing repo test excerpts for API/fixture grounding
        ctx_parts: list[str] = []
        for sf in task.target_src_files:
            rs = rbp.docker_exec(cid, f"head -c 5000 {shlex.quote(sf)}")
            if rs.returncode == 0 and rs.stdout.strip():
                ctx_parts.append(f"=== {sf} (post-patch head) ===\n{rs.stdout}")
        source_ctx = "\n\n".join(ctx_parts)

        test_parts: list[str] = []
        for tf in EXISTING_TEST_FILES.get(task.slug, ()):
            rt = rbp.docker_exec(cid, f"head -c 5000 {shlex.quote(tf)} 2>/dev/null")
            if rt.returncode == 0 and rt.stdout.strip():
                test_parts.append(f"=== {tf} (head) ===\n{rt.stdout}")
        test_ctx = "\n\n".join(test_parts)

        # Reuse r01 ACTS model/CSV (already generated at default effort) if present
        model_path = out_dir / "model.txt"
        csv_path = out_dir / "covering_array.csv"
        r01_model = R01_DIR / task.slug / "llm_acts" / "model.txt"
        r01_csv = R01_DIR / task.slug / "llm_acts" / "covering_array.csv"
        acts_reused = False
        if r01_model.is_file() and r01_csv.is_file() and r01_csv.read_text(encoding="utf-8").strip():
            model_path.write_text(r01_model.read_text(encoding="utf-8"), encoding="utf-8")
            csv_path.write_text(r01_csv.read_text(encoding="utf-8"), encoding="utf-8")
            acts_reused = True
        else:
            ipm_raw = rbp.llm_glm53(
                rbp._ACTS_MODEL_PROMPT.format(instruction=instruction[:6000], patch_diff=diff_excerpt),
                temperature=0.0,
                tracker=tracker,
            )
            ipm_text = rbp.strip_code_fences(ipm_raw, lang="ini")
            model_path.write_text(ipm_text + "\n", encoding="utf-8")
            ra = subprocess.run(
                ["java", "-Ddoi=2", "-Dalgo=ipog", "-Doutput=csv", "-jar", str(rbp.ACTS_JAR), str(model_path), str(csv_path)],
                text=True, capture_output=True, timeout=60, check=True,
            )
            (out_dir / "acts_stdout.txt").write_text(ra.stdout + "\n" + ra.stderr, encoding="utf-8")

        csv_text = csv_path.read_text(encoding="utf-8")
        ca_rows = [l for l in csv_text.splitlines() if l.strip() and not l.startswith("#")]
        ca_subset_lines = ca_rows[:13]  # header + top 12 greedy IPOG rows
        ca_subset_text = "\n".join(ca_subset_lines)

        test_code = rbp.strip_code_fences(
            rbp.llm_glm53(
                _ACTS_GROUNDED_TEST_PROMPT.format(
                    instruction=instruction[:6000],
                    source_ctx=source_ctx[:7000],
                    test_ctx=test_ctx[:7000],
                    csv_text=ca_subset_text,
                ),
                temperature=0.0,
                tracker=tracker,
            ),
            lang="python",
        )

        repair_history: list[dict[str, Any]] = []
        test_file = out_dir / "test_llm_acts.py"
        for round_idx in range(max_repairs + 1):
            test_file.write_text(test_code + "\n", encoding="utf-8")
            rbp.docker_cp_to(cid, test_file, "/tmp/test_llm_acts.py")
            rp = rbp.docker_exec(cid, "python3 -m pytest -v /tmp/test_llm_acts.py", env=env, timeout=120)
            parsed = rbp.parse_pytest_counts(rp.stdout)
            has_setup_err = bool(_SETUP_ERROR_RE.search(rp.stdout))
            repair_history.append({
                "round": round_idx,
                "rc": rp.returncode,
                "pytest_counts": parsed,
                "has_setup_error": has_setup_err,
            })
            if rp.returncode == 0 or not has_setup_err or round_idx == max_repairs:
                break
            repaired = rbp.strip_code_fences(
                rbp.llm_glm53(
                    _ACTS_REPAIR_PROMPT.format(
                        test_code=test_code,
                        pytest_out=rp.stdout[-6000:],
                        test_ctx=test_ctx[:5000],
                    ),
                    temperature=0.0,
                    tracker=tracker,
                ),
                lang="python",
            )
            if repaired.strip():
                test_code = repaired

        (out_dir / "pytest_on_buggy.txt").write_text(rp.stdout, encoding="utf-8")
        (out_dir / "repair_history.json").write_text(json.dumps(repair_history, indent=2) + "\n", encoding="utf-8")
        res = {
            "baseline": "llm_acts_repaired",
            "duration_s": round(time.time() - t0, 2),
            "acts_ok": True,
            "acts_reused": acts_reused,
            "covering_array_rows": max(0, len(ca_rows) - 1),
            "instantiated_rows": max(0, len(ca_subset_lines) - 1),
            "repair_rounds": len(repair_history) - 1,
            "pytest_on_buggy_rc": rp.returncode,
            "pytest_counts": parsed,
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid)


# ---------------------------------------------------------------------------
# Baseline 3: Patch-Aware e-Otter++ (5 variants, top-level tests, diff-aware)
# ---------------------------------------------------------------------------

def run_e_otter_patch_aware(task: rbp.PilotTask, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")
    diff_excerpt = rbp.extract_patch_hunks(patch_text, task.target_src_files, max_chars=7000)

    cid_base = docker_start_strong(task.image, sleep_secs=3600)
    cid_buggy = docker_start_strong(task.image, sleep_secs=3600)
    try:
        rbp.docker_exec(cid_base, "git config --global --add safe.directory /app")
        rbp.apply_task_patch(cid_buggy, task)

        r_files = rbp.docker_exec(cid_base, "git ls-files | head -n 300")
        files_txt = r_files.stdout.strip()

        # Stage 1: Localization (paper Section 2.2)
        loc_resp = rbp.llm_glm53(
            eol.render_prompt(eol.LOCALIZATION_PROMPT, {"ISSUE_DESCRIPTION": instruction[:6000], "FILE_LIST": files_txt}),
            temperature=0.0,
            tracker=tracker,
        )
        patch_files = [p.strip() for p in eol.extract_tag(loc_resp, "PATCH_FILES").split(",") if p.strip()] or list(task.target_src_files)
        test_file = eol.extract_tag(loc_resp, "TEST_FILE") or task.default_test_file
        if not test_file.endswith(".py"):
            test_file = task.default_test_file
        plan_text = eol.extract_tag(loc_resp, "PLAN")

        # Read post-patch source + existing test snippets
        patch_snips: list[str] = [f"--- CANDIDATE PATCH DIFF (verify for edge-case/combination defects!) ---\n{diff_excerpt}"]
        for pf in patch_files[:2]:
            rs = rbp.docker_exec(cid_buggy, f"head -c 3500 {shlex.quote(pf)} 2>/dev/null")
            if rs.returncode == 0 and rs.stdout.strip():
                patch_snips.append(f"--- {pf} (post-patch) ---\n{rs.stdout}")
        patch_snippets = "\n\n".join(patch_snips)

        ref_test = (EXISTING_TEST_FILES.get(task.slug) or (test_file,))[0]
        rt = rbp.docker_exec(cid_buggy, f"head -c 4500 {shlex.quote(ref_test)} 2>/dev/null")
        test_snippet = f"--- {ref_test} ---\n{rt.stdout}" if rt.returncode == 0 and rt.stdout.strip() else ""

        variants = ("planner", "full", "testLoc", "standard", "initTest")
        cands: list[dict[str, Any]] = []
        for variant in variants:
            ctx_block = eol.build_masked_context(variant, patch_snippets=patch_snippets, test_snippet=test_snippet, plan_text=plan_text)
            aug_issue = (
                instruction[:5500]
                + "\n\n[POST-PATCH VERIFICATION DIRECTIVE]\n"
                + "Write a standalone top-level pytest function `def test_...():` (NO `self` parameter) "
                + "that tests subtle multi-condition/edge-case interactions of the candidate patch against the specification."
            )
            gen_resp = rbp.llm_glm53(
                eol.render_prompt(eol.TEST_GEN_PROMPT, {"ISSUE_DESCRIPTION": aug_issue, "CONTEXT_BLOCK": ctx_block, "TEST_FILE": task.default_test_file}),
                0.0,
                tracker=tracker,
            )
            cur_file = task.default_test_file  # standalone file avoids unittest-class self fixture clashes
            cur_code = eol.extract_func_block(gen_resp)
            raw_name = eol.extract_tag(gen_resp, "Function")
            cur_name = raw_name if (raw_name and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw_name)) else eol.infer_test_func_name(cur_code)

            # Algorithm 1 Critic/Repair on c_base (max 1 repair)
            outcome_base, log_base, cov_base, _ = rbp._docker_run_candidate_test(cid_base, cur_file, cur_name, cur_code, collect_cov=True)
            approved = False
            for attempt in range(2):
                critique = rbp.llm_glm53(
                    eol.render_prompt(eol.CRITIC_PROMPT, {"ISSUE_DESCRIPTION": instruction[:6000], "TEST": cur_code, "LOGBEFORE": log_base[-4500:]}),
                    0.0,
                    tracker=tracker,
                )
                decision = eol.extract_tag(critique, "DECISION").lower()
                approved = decision == "yes" and outcome_base != "pass"
                if approved or attempt == 1:
                    break
                repaired = rbp.llm_glm53(
                    eol.render_prompt(
                        eol.REPAIR_PROMPT,
                        {
                            "ISSUE_DESCRIPTION": aug_issue,
                            "TEST": cur_code,
                            "LOGBEFORE": log_base[-4500:],
                            "BUGGY": eol.extract_tag(critique, "Buggy"),
                            "RETR": eol.extract_tag(critique, "Retrieve"),
                            "LOOK": "",
                        },
                    ),
                    0.8,
                    tracker=tracker,
                )
                new_code = eol.extract_func_block(repaired)
                if new_code:
                    cur_code = new_code
                    raw_rn = eol.extract_tag(repaired, "Function")
                    cur_name = raw_rn if (raw_rn and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw_rn)) else eol.infer_test_func_name(cur_code, cur_name)
                outcome_base, log_base, cov_base, _ = rbp._docker_run_candidate_test(cid_base, cur_file, cur_name, cur_code, collect_cov=True)

            outcome_buggy, log_buggy, cov_buggy, _ = rbp._docker_run_candidate_test(cid_buggy, cur_file, cur_name, cur_code, collect_cov=True)
            diff_cov = eol.compute_diff_line_coverage(patch_text, cov_base, cov_buggy)
            safe_name = re.sub(r"[^A-Za-z0-9_]", "_", cur_name)[:64] or "test_reproduce_issue"
            (out_dir / f"cand_{variant}_{safe_name}.py").write_text(cur_code + "\n", encoding="utf-8")
            (out_dir / f"cand_{variant}_buggy.txt").write_text(log_buggy, encoding="utf-8")

            cands.append({
                "variant": variant,
                "test_file": cur_file,
                "test_name": cur_name,
                "outcome_base": outcome_base,
                "outcome_buggy": outcome_buggy,
                "f2p_on_surrogate": outcome_base != "pass" and outcome_buggy == "pass",
                "exposes_buggy": outcome_buggy != "pass",
                "approved": approved,
                "diff_cov": round(diff_cov, 4),
            })

        f2p_pool = [c for c in cands if c["f2p_on_surrogate"]]
        pool = f2p_pool if f2p_pool else cands
        sel_map = None
        for grp in ("assertion_failure", "other_failure", "error", "pass"):
            g = [c for c in pool if c["outcome_base"] == grp]
            if g:
                sel_map = max(g, key=lambda c: (c["diff_cov"], 1 if c["approved"] else 0))
                break
        sel_map = sel_map or cands[0]
        res = {
            "baseline": "e_otter_patch_aware",
            "duration_s": round(time.time() - t0, 2),
            "n_candidates": len(cands),
            "any_candidate_exposes_buggy": any(c["exposes_buggy"] for c in cands),
            "n_candidates_exposing_buggy": sum(1 for c in cands if c["exposes_buggy"]),
            "selected_variant": sel_map["variant"],
            "selected_outcome_base": sel_map["outcome_base"],
            "selected_outcome_buggy": sel_map["outcome_buggy"],
            "selected_exposes_buggy": sel_map["exposes_buggy"],
            "candidates": cands,
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid_base)
        rbp.docker_rm(cid_buggy)


def run_task(task: rbp.PilotTask, out_root: Path, baselines: list[str], *, resume: bool = False) -> dict[str, Any]:
    task_out = out_root / task.slug
    task_out.mkdir(parents=True, exist_ok=True)
    print(f"[START] {task.slug} ({task.benchmark})", flush=True)
    runners = {
        "vanilla_miniswe_continue": lambda: run_vanilla_miniswe_continue(task, task_out / "vanilla_miniswe_continue"),
        "llm_acts_repaired": lambda: run_llm_acts_repaired(task, task_out / "llm_acts_repaired"),
        "e_otter_patch_aware": lambda: run_e_otter_patch_aware(task, task_out / "e_otter_patch_aware"),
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
            brief = {k: v for k, v in r.items() if k not in ("candidates", "finish_summary")}
            print(f"[DONE] {task.slug}/{name} -> {json.dumps(brief)}", flush=True)
        except Exception as exc:
            err_msg = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            results[name] = {"baseline": name, "error": err_msg, "traceback": traceback.format_exc()}
            print(f"[ERROR] {task.slug}/{name}: {err_msg}", flush=True)
    return results


def main() -> None:
    for pk in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ.pop(pk, None)
    parser = argparse.ArgumentParser(description="Run strong-baseline pilot (default effort) on combination-gap tasks")
    parser.add_argument("--tasks", default=",".join(rbp.PILOT_TASKS.keys()))
    parser.add_argument("--baselines", default="vanilla_miniswe_continue,llm_acts_repaired,e_otter_patch_aware")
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
        "diagnostic_reference": "results/baselines/20261125_combination_gap_pilot_n4_glm53_r01 (coverup)",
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
