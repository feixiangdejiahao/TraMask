#!/usr/bin/env python3
"""Pilot runner evaluating CoverUp, LLM+ACTS, and e-Otter++ (lite) with glm-5.3-flash
on confirmed Combination-Gap failures from RoadmapBench and DeepSWE.

All Docker containers are tagged `--label eviweave_run=baseline_pilot` and cleaned up on exit.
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
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTS_JAR = REPO_ROOT / "vendor/baselines/acts/acts_3.2.jar"
COVERUP_ROOT = REPO_ROOT / "vendor/baselines/coverup"
E_OTTER_DIR = REPO_ROOT / "vendor/baselines/e_otter_plus"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "results/baselines/20261125_combination_gap_pilot_n4_glm53_r01"

sys.path.insert(0, str(E_OTTER_DIR))
import e_otter_lite as eol  # noqa: E402


@dataclass(frozen=True)
class PilotTask:
    slug: str
    benchmark: str
    source_trial: str
    image: str
    pkg_dir: str
    tests_dir: str
    default_test_file: str
    target_src_files: tuple[str, ...]
    patch_path: Path
    instruction_path: Path
    apply_excludes: tuple[str, ...] = ()
    coverup_pytest_args: str = "-W ignore::pytest.PytestAssertRewriteWarning -W ignore::pytest.PytestUnraisableExceptionWarning"
    coverup_use_empty_tests_dir: bool = False
    known_gap: str = ""


PILOT_TASKS: dict[str, PilotTask] = {
    "opt-4.6.0-roadmap": PilotTask(
        slug="opt-4.6.0-roadmap",
        benchmark="RoadmapBench (glm-5.3-flash)",
        source_trial="opt-4.6.0-roadmap__1QEImjB",
        image="znpt/roadmapbench-opt-4.6.0-roadmap:latest",
        pkg_dir="optuna",
        tests_dir="tests/gp_tests",
        default_test_file="tests/gp_tests/test_gp_repro.py",
        target_src_files=("optuna/_gp/gp.py",),
        patch_path=REPO_ROOT
        / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/trial-artifacts/opt-4.6.0-roadmap__1QEImjB/artifacts/model.patch",
        instruction_path=REPO_ROOT
        / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/tasks/opt-4.6.0-roadmap/instruction.md",
        apply_excludes=("=1.9.2",),
        known_gap="GPRegressor.posterior(x, joint=True) with multi-dim batched x shapes fails with RuntimeError on shape mismatch",
    ),
    "fal-4.1.0-roadmap": PilotTask(
        slug="fal-4.1.0-roadmap",
        benchmark="RoadmapBench (glm-5.3-flash)",
        source_trial="fal-4.1.0-roadmap__nmBZzS4",
        image="znpt/roadmapbench-fal-4.1.0-roadmap:latest",
        pkg_dir="falcon",
        tests_dir="tests",
        default_test_file="tests/test_static_repro.py",
        target_src_files=("falcon/routing/static.py",),
        patch_path=REPO_ROOT
        / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/trial-artifacts/fal-4.1.0-roadmap__nmBZzS4/artifacts/model.patch",
        instruction_path=REPO_ROOT
        / "results/external_benchmarks/roadmapbench_glm53_flash_20261124/tasks/fal-4.1.0-roadmap/instruction.md",
        coverup_pytest_args="-W ignore::pytest.PytestAssertRewriteWarning -W ignore::pytest.PytestUnraisableExceptionWarning",
        coverup_use_empty_tests_dir=True,
        known_gap="StaticRoute range request when _set_range raises IOError/OSError returns 500 instead of 404 and closes handle",
    ),
    "httpx-streaming-json-iteration": PilotTask(
        slug="httpx-streaming-json-iteration",
        benchmark="DeepSWE (Tier-1 Panel)",
        source_trial="httpx-streaming-json-iteration__asmX2Cz",
        image="public.ecr.aws/d3j8x8q7/swe-bench-202605:kh73snc7v9x3psk69rg4eqvjgs836v5a-v1.1",
        pkg_dir="httpx",
        tests_dir="tests/models",
        default_test_file="tests/models/test_json_stream_repro.py",
        target_src_files=("httpx/_models.py",),
        patch_path=REPO_ROOT / "results/benchmark_datasets/deepswe_replay_inputs_20261025/httpx-streaming-json-iteration__asmX2Cz/model.patch",
        instruction_path=REPO_ROOT / "results/benchmark_datasets/deepswe_replay_inputs_20261025/httpx-streaming-json-iteration__asmX2Cz/instruction.md",
        known_gap="Mid-stream NDJSON DecodingError during streaming iteration leaves response.is_closed == False",
    ),
    "bandit-structured-nosec-directives": PilotTask(
        slug="bandit-structured-nosec-directives",
        benchmark="DeepSWE (Tier-1 Panel)",
        source_trial="bandit-structured-nosec-directiv__odr6xHL",
        image="public.ecr.aws/d3j8x8q7/swe-bench-202605:kh757d8ggvnfaszv8zcav3msy982ma7f-v1.1",
        pkg_dir="bandit",
        tests_dir="tests/unit/core",
        default_test_file="tests/unit/core/test_nosec_repro.py",
        target_src_files=("bandit/core/nosec.py", "bandit/core/manager.py"),
        patch_path=REPO_ROOT / "results/benchmark_datasets/deepswe_replay_inputs_20261025/bandit-structured-nosec-directiv__odr6xHL/model.patch",
        instruction_path=REPO_ROOT / "results/benchmark_datasets/deepswe_replay_inputs_20261025/bandit-structured-nosec-directiv__odr6xHL/instruction.md",
        known_gap="Interior-indented # nosec-begin B602 on multiline statements auto-pops early, and single-test profile collapses specific selectors into BLANKET",
    ),
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass
class TokenTracker:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    estimated_calls: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "estimated_calls": self.estimated_calls,
        }


def parse_coverup_log_usage(log_path: Path) -> dict[str, int]:
    if not log_path.is_file():
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    txt = log_path.read_text(encoding="utf-8", errors="replace")
    usages = re.findall(r'"usage":\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', txt)
    pt = ct = rt = 0
    for u in usages:
        try:
            d = json.loads("{" + u + "}")["usage"]
            pt += int(d.get("prompt_tokens") or 0)
            ct += int(d.get("completion_tokens") or 0)
            rt += int((d.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
        except Exception:
            pass
    return {"calls": len(usages), "prompt_tokens": pt, "completion_tokens": ct, "reasoning_tokens": rt}


def load_glm_creds() -> tuple[str, str]:
    dotenv = eol.load_dotenv(REPO_ROOT / ".env")
    api_key = dotenv.get("api_key") or os.environ.get("OPENAI_API_KEY") or ""
    api_base = (dotenv.get("base_url") or os.environ.get("OPENAI_API_BASE") or "").rstrip("/")
    if api_base and urlparse(api_base).path == "":
        api_base = api_base + "/v1"
    if not api_key or not api_base:
        raise RuntimeError(".env must define non-empty api_key and base_url for glm-5.3-flash")
    return api_key, api_base


def llm_glm53(
    prompt: str,
    temperature: float = 0.0,
    *,
    tracker: TokenTracker | None = None,
    timeout: int = 900,
) -> str:
    import openai

    api_key, api_base = load_glm_creds()
    client = openai.OpenAI(api_key=api_key, base_url=api_base, timeout=timeout)
    stream = client.chat.completions.create(
        model="glm-5.3-flash",
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
        max_tokens=32768,
        stream=True,
        stream_options={"include_usage": True},
    )
    parts: list[str] = []
    usage_obj: Any = None
    for chunk in stream:
        if getattr(chunk, "usage", None):
            usage_obj = chunk.usage
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        delta = getattr(choices[0], "delta", None)
        content = getattr(delta, "content", None) if delta is not None else None
        if content:
            parts.append(content)

    text = "".join(parts)
    if tracker is not None:
        tracker.calls += 1
        if usage_obj is not None:
            tracker.prompt_tokens += int(getattr(usage_obj, "prompt_tokens", 0) or 0)
            tracker.completion_tokens += int(getattr(usage_obj, "completion_tokens", 0) or 0)
            details = getattr(usage_obj, "completion_tokens_details", None)
            tracker.reasoning_tokens += int(getattr(details, "reasoning_tokens", 0) or 0) if details is not None else 0
        else:
            tracker.estimated_calls += 1
            tracker.prompt_tokens += max(1, len(prompt) // 4)
            tracker.completion_tokens += max(1, len(text) // 4)
    if not text.strip():
        raise RuntimeError(f"Empty content returned by glm-5.3-flash (usage={tracker.as_dict() if tracker else None})")
    return text


def docker_start(
    image: str,
    *,
    network: str = "none",
    mounts: list[tuple[Path, str, str]] | None = None,
    sleep_secs: int = 1200,
) -> str:
    cmd = ["docker", "run", "-d", "--rm", "--label", "eviweave_run=baseline_pilot", "--network", network, "-w", "/app"]
    for src, dst, mode in mounts or []:
        cmd.extend(["-v", f"{src}:{dst}:{mode}"])
    cmd.extend([image, "sleep", f"{sleep_secs}s"])
    return subprocess.run(cmd, check=True, text=True, capture_output=True).stdout.strip()


def docker_rm(cid: str) -> None:
    subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def docker_exec(
    cid: str,
    cmd: str,
    *,
    env: dict[str, str] | None = None,
    timeout: int = 300,
) -> subprocess.CompletedProcess[str]:
    full_cmd = ["docker", "exec", "-w", "/app"]
    for k, v in (env or {}).items():
        full_cmd.extend(["-e", f"{k}={v}"])
    full_cmd.extend([cid, "bash", "-c", cmd])
    return subprocess.run(full_cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)


def docker_cp_to(cid: str, local_path: Path, dest_path: str) -> None:
    subprocess.run(["docker", "cp", str(local_path), f"{cid}:{dest_path}"], check=True)


def docker_cp_text(cid: str, content: str, dest_path: str) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
        tf.write(content)
        tmp_p = Path(tf.name)
    try:
        docker_cp_to(cid, tmp_p, dest_path)
    finally:
        tmp_p.unlink(missing_ok=True)


def apply_task_patch(cid: str, task: PilotTask) -> None:
    docker_cp_to(cid, task.patch_path, "/tmp/model.patch")
    excl = " ".join(f"--exclude={shlex.quote(e)}" for e in task.apply_excludes)
    cmd = f"git config --global --add safe.directory /app && git apply {excl} --whitespace=nowarn /tmp/model.patch"
    r = docker_exec(cid, cmd)
    if r.returncode != 0:
        raise RuntimeError(f"git apply failed for {task.slug}: rc={r.returncode}\n{r.stdout[:1200]}")


def extract_patch_hunks(patch_text: str, target_files: tuple[str, ...], max_chars: int = 10000) -> str:
    sections: list[str] = []
    cur: list[str] = []
    keep = False
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            if cur and keep:
                sections.append("\n".join(cur))
            cur = [line]
            keep = any(f" b/{tf}" in line for tf in target_files)
        else:
            cur.append(line)
    if cur and keep:
        sections.append("\n".join(cur))
    out = "\n\n".join(sections) if sections else patch_text
    return out[:max_chars] + ("\n... [truncated]" if len(out) > max_chars else "")


def strip_code_fences(text: str, lang: str = "python") -> str:
    m = re.search(rf"```(?:{lang})?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    m2 = re.search(r"```\s*(.*?)```", text, re.DOTALL)
    return m2.group(1).strip() if m2 else text.strip()


def parse_pytest_counts(output: str) -> dict[str, Any]:
    counts: dict[str, Any] = {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "failed_tests": [],
    }
    for key in ("passed", "failed", "error", "errors", "skipped"):
        m = re.search(rf"\b(\d+)\s+{key}\b", output)
        if m:
            norm = "errors" if key in ("error", "errors") else key
            counts[norm] = max(counts[norm], int(m.group(1)))
    counts["failed_tests"] = re.findall(r"^FAILED\s+([^\s]+)", output, re.MULTILINE)
    if not counts["failed_tests"]:
        counts["failed_tests"] = re.findall(r"^ERROR\s+([^\s]+)", output, re.MULTILINE)
    return counts


# =====================================================================
# Baseline 1: CoverUp (FSE 2025)
# =====================================================================
_COVERUP_BOOTSTRAP = """import os, sys
sys.path.insert(0, "/opt/coverup/repo/src")
if "/opt/coverup/.venv/lib/python3.12/site-packages" not in sys.path:
    sys.path.append("/opt/coverup/.venv/lib/python3.12/site-packages")
import litellm
litellm.register_model({
    "openai/glm-5.3-flash": {
        "max_tokens": 16384,
        "max_input_tokens": 200000,
        "input_cost_per_token": 0.0,
        "output_cost_per_token": 0.0,
        "litellm_provider": "openai",
        "mode": "chat",
        "supports_function_calling": True,
    },
    "glm-5.3-flash": {
        "max_tokens": 16384,
        "max_input_tokens": 200000,
        "input_cost_per_token": 0.0,
        "output_cost_per_token": 0.0,
        "litellm_provider": "openai",
        "mode": "chat",
        "supports_function_calling": True,
    },
})
from coverup.coverup import main
sys.exit(main())
"""


def run_coverup(task: PilotTask, out_dir: Path, api_key: str, api_base: str) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    gen_dir = out_dir / "generated_tests"
    gen_dir.mkdir(exist_ok=True)
    t0 = time.time()
    cid = docker_start(
        task.image,
        network="host",
        mounts=[(COVERUP_ROOT, "/opt/coverup", "ro"), (out_dir, "/out", "rw")],
        sleep_secs=900,
    )
    try:
        apply_task_patch(cid, task)
        docker_cp_text(cid, _COVERUP_BOOTSTRAP, "/tmp/run_coverup.py")

        src_args = " ".join(shlex.quote(f) for f in task.target_src_files)
        env = {
            "OPENAI_API_KEY": api_key,
            "OPENAI_API_BASE": api_base,
            "OPENAI_BASE_URL": api_base,
            "PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        tests_dir_eff = "/tmp/coverup_empty_tests" if task.coverup_use_empty_tests_dir else task.tests_dir
        if task.coverup_use_empty_tests_dir:
            docker_exec(cid, f"rm -rf {shlex.quote(tests_dir_eff)} && mkdir -p {shlex.quote(tests_dir_eff)}")

        cmd = (
            f"python3 /tmp/run_coverup.py "
            f"--package-dir {shlex.quote(task.pkg_dir)} "
            f"--tests-dir {shlex.quote(tests_dir_eff)} "
            f"--prefix coverup_pilot "
            f"--model openai/glm-5.3-flash "
            f"--max-attempts 1 --max-concurrency 2 --no-checkpoint --no-isolate-tests --disable-failing "
            f"--pytest-args {shlex.quote(task.coverup_pytest_args)} "
            f"--log-file /out/coverup.log "
            f"{src_args}"
        )
        timed_out = False
        try:
            r = docker_exec(cid, cmd, env=env, timeout=480)
            stdout = r.stdout
            rc = r.returncode
        except subprocess.TimeoutExpired as te:
            timed_out = True
            stdout = (te.stdout or "") if isinstance(te.stdout, str) else ((te.stdout or b"").decode("utf-8", "replace"))
            rc = -1

        (out_dir / "coverup_stdout.txt").write_text(stdout, encoding="utf-8")

        # Collect generated coverup_pilot*.py files and run pytest -v on them against c_buggy
        r_list = docker_exec(
            cid,
            f"find {shlex.quote(tests_dir_eff)} -maxdepth 3 -name 'test_coverup_pilot*.py'",
        )
        gen_paths = [l.strip() for l in r_list.stdout.splitlines() if l.strip().endswith(".py")]
        for gp in gen_paths:
            docker_exec(cid, f"cp {shlex.quote(gp)} /out/generated_tests/")

        pytest_out = ""
        pytest_rc = None
        if gen_paths:
            gp_args = " ".join(shlex.quote(p) for p in gen_paths)
            rp = docker_exec(
                cid,
                f"python3 -m pytest -v {gp_args}",
                env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=120,
            )
            pytest_out = rp.stdout
            pytest_rc = rp.returncode
            (out_dir / "pytest_on_buggy.txt").write_text(pytest_out, encoding="utf-8")

        parsed = parse_pytest_counts(pytest_out) if pytest_out else {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failed_tests": []}
        cov_matches = re.findall(r"Measuring coverage\.\.\.\s+([0-9.]+%)", stdout)
        stat_matches = re.findall(r"G=(\d+),\s*F=(\d+),\s*U=(\d+)", stdout)
        res = {
            "baseline": "coverup",
            "duration_s": round(time.time() - t0, 2),
            "returncode": rc,
            "timed_out": timed_out,
            "coverage_progression": cov_matches,
            "coverup_segment_stats": stat_matches[-1] if stat_matches else None,
            "generated_test_files": [Path(p).name for p in gen_paths],
            "pytest_on_buggy_rc": pytest_rc,
            "pytest_counts": parsed,
            "token_usage": parse_coverup_log_usage(out_dir / "coverup.log"),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
        return res
    finally:
        docker_rm(cid)


# =====================================================================
# Baseline 2: LLM+ACTS (NIST ACTS 3.2)
# =====================================================================
_ACTS_MODEL_PROMPT = """You are a combinatorial software testing engineer building a NIST ACTS 3.2 Input Parameter Model (IPM).
Given the task specification and modified code diff below, model the interacting options, input modes/shapes, edge conditions, error paths, and cross-parameter constraints that determine combined behavior of the changed feature.

Return ONLY valid NIST ACTS 3.2 text input format (do NOT add markdown fences or prose).
Required format rules:
- `[System]` section with `Name: FeatureModel`
- `[Parameter]` section with 4 to 7 parameters using `Name (enum) : val1, val2, ...` or `Name (int) : 0, 1, 2` or `Name (boolean) : true, false`
- `[Constraint]` section ONLY if invalid combinations must be forbidden, using ACTS syntax like `ParamA = "val" => ParamB = false` (or omit `[Constraint]` if none).
- Avoid spaces or special symbols in parameter names and enum values (use snake_case identifiers).

Task Specification:
{instruction}

Modified Source Diff Excerpt:
{patch_diff}
"""

_ACTS_TEST_PROMPT = """You are an expert Python test engineer instantiating executable pytest test cases from a NIST ACTS 2-wise covering array.
Write a standalone pytest file `test_llm_acts.py` strictly based on the Task Specification (the behavioral ground truth) and the Target Source Signatures below. Do NOT copy bugs from any implementation; assert the behavior REQUIRED by the Task Specification!

Rules:
- Each row in the ACTS 2-wise Covering Array MUST be executed as a concrete test (e.g. `@pytest.mark.parametrize` or distinct `def test_acts_row_<i>():`).
- All imports go cleanly inside the file; make sure tests run under pytest without external files or network.
- Output ONLY pure Python code (no explanations outside comments).

Task Specification:
{instruction}

Target Source Context:
{source_ctx}

NIST ACTS 2-wise Covering Array (CSV):
{csv_text}
"""


def run_llm_acts(task: PilotTask, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = TokenTracker()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")
    diff_excerpt = extract_patch_hunks(patch_text, task.target_src_files)

    cid = docker_start(
        task.image,
        network="none",
        mounts=[(COVERUP_ROOT, "/opt/coverup", "ro")],
        sleep_secs=1800,
    )
    try:
        apply_task_patch(cid, task)

        # Read modified files + existing related test excerpt from c_buggy container for accurate imports/APIs
        ctx_parts: list[str] = []
        for sf in task.target_src_files:
            rs = docker_exec(cid, f"head -c 5000 {shlex.quote(sf)}")
            if rs.returncode == 0:
                ctx_parts.append(f"=== {sf} (post-patch head) ===\n{rs.stdout}")
        source_ctx = "\n\n".join(ctx_parts)

        model_path = out_dir / "model.txt"
        csv_path = out_dir / "covering_array.csv"
        acts_reused = False
        acts_attempts = 0
        acts_ok = False
        if model_path.is_file() and csv_path.is_file() and csv_path.read_text(encoding="utf-8").strip():
            acts_reused = True
            acts_ok = True
        else:
            ipm_raw = llm_glm53(
                _ACTS_MODEL_PROMPT.format(instruction=instruction[:6000], patch_diff=diff_excerpt),
                temperature=0.0,
                tracker=tracker,
            )
            ipm_text = strip_code_fences(ipm_raw, lang="ini")
            acts_log = ""
            for attempt in range(2):
                acts_attempts += 1
                model_path.write_text(ipm_text + "\n", encoding="utf-8")
                ra = subprocess.run(
                    ["java", "-Ddoi=2", "-Dalgo=ipog", "-Doutput=csv", "-jar", str(ACTS_JAR), str(model_path), str(csv_path)],
                    text=True,
                    capture_output=True,
                    timeout=60,
                )
                acts_log += f"--- Attempt {attempt+1} rc={ra.returncode} ---\n{ra.stdout}\n{ra.stderr}\n"
                if ra.returncode == 0 and csv_path.is_file() and csv_path.read_text(encoding="utf-8").strip():
                    acts_ok = True
                    break
                repair_p = (
                    f"NIST ACTS 3.2 rejected this model:\n{ipm_text}\n\nError:\n{ra.stdout}\n{ra.stderr}\n\n"
                    "Fix ONLY the ACTS syntax and output the corrected raw model with [System] and [Parameter] sections."
                )
                ipm_text = strip_code_fences(llm_glm53(repair_p, temperature=0.0, tracker=tracker), lang="ini")

            (out_dir / "acts_stdout.txt").write_text(acts_log, encoding="utf-8")
            if not acts_ok:
                res = {
                    "baseline": "llm_acts",
                    "duration_s": round(time.time() - t0, 2),
                    "acts_ok": False,
                    "acts_attempts": acts_attempts,
                    "token_usage": tracker.as_dict(),
                }
                (out_dir / "summary.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
                return res

        csv_text = csv_path.read_text(encoding="utf-8")
        ca_rows = [l for l in csv_text.splitlines() if l.strip() and not l.startswith("#")]
        ca_subset_lines = ca_rows[:13]  # header + top 12 greedy IPOG rows
        ca_subset_text = "\n".join(ca_subset_lines)

        # Step C: Instantiate pytest test file
        test_code = strip_code_fences(
            llm_glm53(
                _ACTS_TEST_PROMPT.format(instruction=instruction[:6000], source_ctx=source_ctx[:8000], csv_text=ca_subset_text),
                temperature=0.0,
                tracker=tracker,
            ),
            lang="python",
        )
        test_file = out_dir / "test_llm_acts.py"
        test_file.write_text(test_code + "\n", encoding="utf-8")

        # Step D: Run on c_buggy container
        docker_cp_to(cid, test_file, "/tmp/test_llm_acts.py")
        rp = docker_exec(
            cid,
            "python3 -m pytest -v /tmp/test_llm_acts.py",
            env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=120,
        )
        (out_dir / "pytest_on_buggy.txt").write_text(rp.stdout, encoding="utf-8")
        parsed = parse_pytest_counts(rp.stdout)
        res = {
            "baseline": "llm_acts",
            "duration_s": round(time.time() - t0, 2),
            "acts_ok": True,
            "acts_reused": acts_reused,
            "acts_attempts": acts_attempts,
            "covering_array_rows": max(0, len(ca_rows) - 1),
            "instantiated_rows": max(0, len(ca_subset_lines) - 1),
            "pytest_on_buggy_rc": rp.returncode,
            "pytest_counts": parsed,
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
        return res
    finally:
        docker_rm(cid)


# =====================================================================
# Baseline 3: e-Otter++ (lite, container-backed)
# =====================================================================
_DOCKER_TRACE_RUNNER = """import json, os, sys, trace
import pytest
out_json = sys.argv[1]
pytest_args = sys.argv[2:]
root = os.path.realpath(os.getcwd())
if root not in sys.path:
    sys.path.insert(0, root)
tracer = trace.Trace(count=1, trace=0)
rc = 1
try:
    rc = int(tracer.runfunc(pytest.main, pytest_args))
finally:
    hits = {}
    for (fname, lineno), cnt in tracer.results().counts.items():
        if cnt > 0:
            rpath = os.path.realpath(fname)
            if rpath.startswith(root + os.sep):
                rel = os.path.relpath(rpath, root).replace(os.sep, "/")
                hits.setdefault(rel, set()).add(int(lineno))
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump({k: sorted(v) for k, v in hits.items()}, fh)
sys.exit(rc)
"""


def _docker_run_candidate_test(
    cid: str,
    test_file: str,
    test_name: str,
    test_code: str,
    *,
    collect_cov: bool = False,
) -> tuple[str, str, dict[str, set[int]], str]:
    r_exists = docker_exec(cid, f"test -f {shlex.quote(test_file)} && cat {shlex.quote(test_file)}")
    existed = r_exists.returncode == 0
    existing = r_exists.stdout if existed else ""
    updated = eol.insert_or_replace_test(existing, test_name, test_code, is_python=True)

    docker_exec(cid, f"mkdir -p {shlex.quote(str(Path(test_file).parent))}")
    docker_cp_text(cid, updated, f"/app/{test_file}")

    env = {"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
    cov: dict[str, set[int]] = {}
    if collect_cov:
        docker_cp_text(cid, _DOCKER_TRACE_RUNNER, "/tmp/docker_trace_runner.py")
        rp = docker_exec(
            cid,
            f"python3 /tmp/docker_trace_runner.py /tmp/cov.json -v {shlex.quote(test_file)} -k {shlex.quote(test_name)}",
            env=env,
            timeout=90,
        )
        rcov = docker_exec(cid, "cat /tmp/cov.json 2>/dev/null || echo '{}'")
        try:
            cov = {k: set(v) for k, v in json.loads(rcov.stdout).items()}
        except Exception:
            cov = {}
    else:
        rp = docker_exec(
            cid,
            f"python3 -m pytest -v {shlex.quote(test_file)} -k {shlex.quote(test_name)}",
            env=env,
            timeout=90,
        )

    outcome = eol.classify_outcome(rp.returncode, rp.stdout)
    # Restore exact pre-test file content without ever reverting model.patch
    if existed:
        docker_cp_text(cid, existing, f"/app/{test_file}")
    else:
        docker_exec(cid, f"rm -f {shlex.quote(test_file)}")
    return outcome, rp.stdout, cov, updated


def run_e_otter_plus(task: PilotTask, out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = TokenTracker()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")

    cid_base = docker_start(task.image, network="none", mounts=[(COVERUP_ROOT, "/opt/coverup", "ro")], sleep_secs=1800)
    cid_buggy = docker_start(task.image, network="none", mounts=[(COVERUP_ROOT, "/opt/coverup", "ro")], sleep_secs=1800)
    try:
        docker_exec(cid_base, "git config --global --add safe.directory /app")
        apply_task_patch(cid_buggy, task)

        # Repo file listing from c_base
        r_files = docker_exec(cid_base, "git ls-files | head -n 300")
        files_txt = r_files.stdout.strip()

        # Stage 1: Localization (paper Section 2.2)
        loc_resp = llm_glm53(
            eol.render_prompt(eol.LOCALIZATION_PROMPT, {"ISSUE_DESCRIPTION": instruction[:6000], "FILE_LIST": files_txt}),
            temperature=0.0,
            tracker=tracker,
        )
        patch_files = [p.strip() for p in eol.extract_tag(loc_resp, "PATCH_FILES").split(",") if p.strip()]
        if not patch_files:
            patch_files = list(task.target_src_files)
        test_file = eol.extract_tag(loc_resp, "TEST_FILE") or task.default_test_file
        if not test_file.endswith(".py"):
            test_file = task.default_test_file
        plan_text = eol.extract_tag(loc_resp, "PLAN")

        # Read localized source + test context from c_base
        patch_snips: list[str] = []
        for pf in patch_files[:3]:
            rs = docker_exec(cid_base, f"head -c 5000 {shlex.quote(pf)} 2>/dev/null")
            if rs.returncode == 0 and rs.stdout.strip():
                patch_snips.append(f"--- {pf} ---\n{rs.stdout}")
        patch_snippets = "\n\n".join(patch_snips)
        rt = docker_exec(cid_base, f"head -c 4500 {shlex.quote(test_file)} 2>/dev/null")
        test_snippet = f"--- {test_file} ---\n{rt.stdout}" if rt.returncode == 0 and rt.stdout.strip() else ""

        # Lookup function helper in c_base via python -c
        def _lookup_fn(sym: str) -> str:
            clean = re.sub(r"[^A-Za-z0-9_.]", "", sym).split(".")[-1].strip()
            if not clean:
                return ""
            script = (
                "import ast, pathlib; "
                f"sym={clean!r}; "
                "hits=[]\n"
                "for p in sorted(pathlib.Path('.').rglob('*.py')):\n"
                "  try: s=p.read_text('utf-8','replace'); t=ast.parse(s)\n"
                "  except Exception: continue\n"
                "  ls=s.splitlines()\n"
                "  for n in ast.walk(t):\n"
                "    if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)) and n.name==sym:\n"
                "      hits.append(f'# {p}:{n.lineno}\\n' + '\\n'.join(ls[n.lineno-1:n.end_lineno]))\n"
                "      if len(hits)>=2: break\n"
                "  if len(hits)>=2: break\n"
                "print('\\n\\n'.join(hits)[:4000])"
            )
            rr = docker_exec(cid_base, f"python3 -c {shlex.quote(script)}")
            return rr.stdout.strip() if rr.returncode == 0 else ""

        # Stage 2 + Stage 3: 5 representative heterogeneous variants + Algorithm 1 Critic/Repair loop on c_base
        variants = ("planner", "full", "testLoc", "standard", "initTest")
        cands: list[dict[str, Any]] = []
        for variant in variants:
            if variant in eol.MORPH_VARIANTS:
                eff_issue = llm_glm53(
                    eol.render_prompt(eol.MORPH_PROMPTS[variant], {"ISSUE": instruction[:6000]}), 0.0, tracker=tracker
                ) or instruction
                ctx_block = eol.build_masked_context("full", patch_snippets=patch_snippets, test_snippet=test_snippet, plan_text="")
            else:
                eff_issue = instruction
                ctx_block = eol.build_masked_context(variant, patch_snippets=patch_snippets, test_snippet=test_snippet, plan_text=plan_text)

            gen_resp = llm_glm53(
                eol.render_prompt(
                    eol.TEST_GEN_PROMPT,
                    {"ISSUE_DESCRIPTION": eff_issue[:6000], "CONTEXT_BLOCK": ctx_block, "TEST_FILE": test_file},
                ),
                0.0,
                tracker=tracker,
            )
            cur_file = eol.extract_tag(gen_resp, "File") or test_file
            if not cur_file.endswith(".py"):
                cur_file = test_file
            cur_code = eol.extract_func_block(gen_resp)
            raw_name = eol.extract_tag(gen_resp, "Function")
            cur_name = raw_name if (raw_name and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw_name)) else eol.infer_test_func_name(cur_code)

            # Algorithm 1 loop on c_base (max_repair_attempts=1)
            outcome_base, log_base, cov_base, _ = _docker_run_candidate_test(cid_base, cur_file, cur_name, cur_code, collect_cov=True)
            attempts = 0
            approved = False
            for attempt in range(2):
                critique = llm_glm53(
                    eol.render_prompt(
                        eol.CRITIC_PROMPT,
                        {"ISSUE_DESCRIPTION": instruction[:6000], "TEST": cur_code, "LOGBEFORE": log_base[-5000:]},
                    ),
                    0.0,
                    tracker=tracker,
                )
                decision = eol.extract_tag(critique, "DECISION").lower()
                approved = decision == "yes" and outcome_base != "pass"
                if approved or attempt == 1:
                    break
                look_sym = eol.extract_tag(critique, "Look")
                look_src = _lookup_fn(look_sym) if look_sym else ""
                repaired = llm_glm53(
                    eol.render_prompt(
                        eol.REPAIR_PROMPT,
                        {
                            "ISSUE_DESCRIPTION": instruction[:6000],
                            "TEST": cur_code,
                            "LOGBEFORE": log_base[-5000:],
                            "BUGGY": eol.extract_tag(critique, "Buggy"),
                            "RETR": eol.extract_tag(critique, "Retrieve"),
                            "LOOK": look_src,
                        },
                    ),
                    0.8,
                    tracker=tracker,
                )
                new_code = eol.extract_func_block(repaired)
                if new_code:
                    cur_code = new_code
                    cur_file = eol.extract_tag(repaired, "File") or cur_file
                    raw_rname = eol.extract_tag(repaired, "Function")
                    cur_name = raw_rname if (raw_rname and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", raw_rname)) else eol.infer_test_func_name(cur_code, cur_name)
                attempts += 1
                outcome_base, log_base, cov_base, _ = _docker_run_candidate_test(cid_base, cur_file, cur_name, cur_code, collect_cov=True)

            # Evaluate candidate against c_buggy (surrogate = candidate patch under test)
            outcome_buggy, log_buggy, cov_buggy, full_test_text = _docker_run_candidate_test(
                cid_buggy, cur_file, cur_name, cur_code, collect_cov=True
            )
            diff_cov = eol.compute_diff_line_coverage(patch_text, cov_base, cov_buggy)
            is_f2p_on_buggy = outcome_base != "pass" and outcome_buggy == "pass"
            exposes_buggy = outcome_buggy != "pass"

            safe_name = re.sub(r"[^A-Za-z0-9_]", "_", cur_name)[:64] or "test_reproduce_issue"
            (out_dir / f"cand_{variant}_{safe_name}.py").write_text(cur_code + "\n", encoding="utf-8")
            (out_dir / f"cand_{variant}_buggy.txt").write_text(log_buggy, encoding="utf-8")

            cands.append(
                {
                    "variant": variant,
                    "test_file": cur_file,
                    "test_name": cur_name,
                    "repair_attempts": attempts,
                    "critic_approved": approved,
                    "outcome_base": outcome_base,
                    "outcome_buggy": outcome_buggy,
                    "f2p_on_surrogate": is_f2p_on_buggy,
                    "exposes_defect_on_buggy": exposes_buggy,
                    "diff_coverage": round(diff_cov, 4),
                    "log_buggy_tail": log_buggy[-1200:],
                }
            )

        # Apply Section 3.3 e-Otter++ selector (prefer F->P on surrogate, else all; rank assertion_failure > other > error > pass, tie-break diff_coverage)
        f2p_pool = [c for c in cands if c["f2p_on_surrogate"]]
        pool = f2p_pool if f2p_pool else cands
        selected = None
        for grp in ("assertion_failure", "other_failure", "error", "pass"):
            g = [c for c in pool if c["outcome_base"] == grp]
            if g:
                selected = max(g, key=lambda c: (c["diff_coverage"], 1 if c["critic_approved"] else 0))
                break
        selected = selected or cands[0]

        res = {
            "baseline": "e_otter_plus",
            "duration_s": round(time.time() - t0, 2),
            "localization": {"patch_files": patch_files, "test_file": test_file},
            "n_candidates": len(cands),
            "any_candidate_exposes_buggy": any(c["exposes_defect_on_buggy"] for c in cands),
            "n_candidates_exposing_buggy": sum(1 for c in cands if c["exposes_defect_on_buggy"]),
            "selected_variant": selected["variant"],
            "selected_outcome_base": selected["outcome_base"],
            "selected_outcome_buggy": selected["outcome_buggy"],
            "selected_exposes_buggy": selected["exposes_defect_on_buggy"],
            "token_usage": tracker.as_dict(),
            "candidates": cands,
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
        return res
    finally:
        docker_rm(cid_base)
        docker_rm(cid_buggy)


def run_task_all_baselines(task: PilotTask, output_root: Path, api_key: str, api_base: str, *, resume: bool = False) -> dict[str, Any]:
    task_out = output_root / task.slug
    task_out.mkdir(parents=True, exist_ok=True)
    print(f"[START] {task.slug} ({task.benchmark})", flush=True)
    results: dict[str, Any] = {"slug": task.slug, "benchmark": task.benchmark, "source_trial": task.source_trial, "known_gap": task.known_gap}

    for name, fn in [
        ("coverup", lambda: run_coverup(task, task_out / "coverup", api_key, api_base)),
        ("llm_acts", lambda: run_llm_acts(task, task_out / "llm_acts")),
        ("e_otter_plus", lambda: run_e_otter_plus(task, task_out / "e_otter_plus")),
    ]:
        sfile = task_out / name / "summary.json"
        if resume and sfile.is_file():
            try:
                existing = json.loads(sfile.read_text(encoding="utf-8"))
                coverup_ok = name == "coverup" and len(existing.get("generated_test_files") or []) > 0
                acts_ok = (
                    name == "llm_acts"
                    and bool(existing.get("acts_ok"))
                    and existing.get("pytest_on_buggy_rc") not in (None, 5)
                    and not existing.get("error")
                )
                otter_ok = (
                    name == "e_otter_plus"
                    and int(existing.get("n_candidates") or 0) > 0
                    and not existing.get("error")
                )
                if coverup_ok or acts_ok or otter_ok:
                    if name == "coverup" and "token_usage" not in existing:
                        existing["token_usage"] = parse_coverup_log_usage(task_out / "coverup" / "coverup.log")
                        sfile.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
                    results[name] = existing
                    print(f"[RESUME] {task.slug}/{name} kept existing result", flush=True)
                    continue
            except Exception:
                pass
        try:
            r = fn()
            results[name] = r
            print(f"[DONE] {task.slug}/{name} -> {json.dumps({k: v for k, v in r.items() if k != 'candidates'})}", flush=True)
        except Exception as exc:
            err_msg = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            results[name] = {"baseline": name, "error": err_msg, "traceback": traceback.format_exc()}
            print(f"[ERROR] {task.slug}/{name}: {err_msg}", flush=True)
    return results


def main() -> None:
    for pk in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ.pop(pk, None)
    parser = argparse.ArgumentParser(description="Run 3-baseline test-augmentation pilot on combination-gap tasks")
    parser.add_argument("--tasks", default=",".join(PILOT_TASKS.keys()), help="Comma-separated task slugs")
    parser.add_argument("--workers", type=int, default=4, help="Parallel task workers")
    parser.add_argument("--resume", action="store_true", help="Reuse non-error, non-timeout summary.json files")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    api_key, api_base = load_glm_creds()
    target_slugs = [s.strip() for s in args.tasks.split(",") if s.strip()]
    tasks = [PILOT_TASKS[s] for s in target_slugs]

    args.output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "run_id": args.output_dir.name,
        "started_at": utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "baselines": ["coverup", "llm_acts", "e_otter_plus"],
        "tasks": [
            {
                "slug": t.slug,
                "benchmark": t.benchmark,
                "source_trial": t.source_trial,
                "image": t.image,
                "target_src_files": list(t.target_src_files),
                "patch_path": str(t.patch_path.relative_to(REPO_ROOT)),
                "instruction_path": str(t.instruction_path.relative_to(REPO_ROOT)),
                "known_gap": t.known_gap,
            }
            for t in tasks
        ],
    }
    (args.output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    rows: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(run_task_all_baselines, t, args.output_dir, api_key, api_base, resume=args.resume): t.slug for t in tasks}
        for fut in as_completed(futs):
            rows.append(fut.result())

    order = {s: i for i, s in enumerate(target_slugs)}
    rows.sort(key=lambda r: order.get(r["slug"], 999))
    summary = {
        "run_id": args.output_dir.name,
        "finished_at": utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "n_tasks": len(rows),
        "tasks": rows,
    }
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"ALL_DONE output={args.output_dir / 'summary.json'}", flush=True)


if __name__ == "__main__":
    main()
