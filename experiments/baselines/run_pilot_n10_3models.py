#!/usr/bin/env python3
"""Unified 2-benchmark x 3-model x 10-task x 4-baseline pilot runner.

Baselines:
  1. testora_spec_oracle : Task-adapted Testora (ICSE 2026) Spec-Oracle
  2. traj_comb_prompt    : Full-trajectory mini-swe-agent continuation (20-step cap)
  3. llm_acts_repaired   : Grounded NIST ACTS 3.2 (ICST 2013) + <=2 execution repair rounds
  4. coverup             : CoverUp (FSE 2025, 480s cap, coverage-guided contrast)

Models & APIs (from .env):
  - gpt-6-luna        : OpenAI official API (openai_api_key + proxy http://127.0.0.1:17890)
  - deepseek-v4-flash : Internal OpenAI-compatible API (api_key + base_url)
  - glm-5.3-flash     : Internal OpenAI-compatible API (api_key + base_url)

All Docker containers are tagged `--label eviweave_run=pilot_n10_3models`.
"""

from __future__ import annotations

import argparse
import json
import os
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
os.environ.setdefault("XDG_CONFIG_HOME", "/tmp")
os.environ.setdefault("MSWEA_COST_TRACKING", "ignore_errors")
os.environ.setdefault("MSWEA_CONFIGURED", "true")

import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_DIR = REPO_ROOT / "results/baselines/20261128_pilot_n10_3models_r01"
DEFAULT_MANIFEST = DEFAULT_OUT_DIR / "manifest_n60.json"
PROXY_URL = "http://127.0.0.1:17890"
CONTAINER_LABEL = "eviweave_run=pilot_n10_3models"

sys.path.insert(0, str(REPO_ROOT / "experiments/baselines"))
sys.path.insert(0, str(REPO_ROOT / "vendor/baselines/testora/repo/src"))

import run_baseline_pilot as rbp  # noqa: E402
import run_strong_baselines_pilot as rsbp  # noqa: E402
import run_testora_pbt_pilot as rtp  # noqa: E402
import run_testora_spec_oracle as rtso  # noqa: E402
from testora.prompts.RegressionTestGeneratorPromptV2 import RegressionTestGeneratorPromptV2  # noqa: E402
from testora.prompts.UndefinedRefsFixingPrompt import UndefinedRefsFixingPrompt  # noqa: E402

SUMMARY_LOCK = threading.Lock()
ALL_BASELINES = ("testora_spec_oracle", "traj_comb_prompt", "llm_acts_repaired", "coverup")


# ---------------------------------------------------------------------------
# Credentials & Multi-Model LLM Layer
# ---------------------------------------------------------------------------

def load_dotenv_dict(path: Path = REPO_ROOT / ".env") -> dict[str, str]:
    env: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def get_model_creds(model: str) -> dict[str, str | None]:
    dotenv = load_dotenv_dict()
    if model == "gpt-6-luna":
        key = dotenv.get("openai_api_key") or ""
        if not key:
            raise RuntimeError(".env must define openai_api_key for gpt-6-luna")
        return {"api_key": key, "base_url": None, "proxy": PROXY_URL, "api_type": "responses"}
    key = dotenv.get("api_key") or ""
    base = (dotenv.get("base_url") or "").rstrip("/")
    if base and urlparse(base).path == "":
        base = base + "/v1"
    if not key or not base:
        raise RuntimeError(f".env must define api_key and base_url for {model}")
    return {"api_key": key, "base_url": base, "proxy": None, "api_type": "chat"}


def _retry_sleep(attempt: int) -> None:
    time.sleep(min(30, 3 * (2 ** attempt)))


def call_llm(
    model: str,
    prompt: str,
    *,
    temperature: float = 0.0,
    tracker: rbp.TokenTracker | None = None,
    timeout: int = 600,
    max_retries: int = 4,
) -> str:
    import httpx
    import openai

    creds = get_model_creds(model)
    last_err: Exception | None = None
    for attempt in range(max_retries):
        try:
            if creds["api_type"] == "responses":
                http_client = httpx.Client(proxy=creds["proxy"], timeout=timeout)
                try:
                    client = openai.OpenAI(api_key=creds["api_key"], http_client=http_client, timeout=timeout)
                    stream = client.responses.create(
                        model=model,
                        input=prompt,
                        stream=True,
                    )
                    final_resp = None
                    delta_parts: list[str] = []
                    for ev in stream:
                        et = str(getattr(ev, "type", ""))
                        if et == "response.output_text.delta":
                            d = getattr(ev, "delta", None)
                            if d:
                                delta_parts.append(d)
                        elif et == "response.completed":
                            final_resp = getattr(ev, "response", None)
                        elif et == "response.failed":
                            raise RuntimeError(f"OpenAI responses stream failed: {ev}")
                    text = "".join(delta_parts)
                    if not text and final_resp is not None:
                        text = getattr(final_resp, "output_text", "") or ""
                    usage = getattr(final_resp, "usage", None) if final_resp is not None else None
                    if tracker is not None:
                        tracker.calls += 1
                        if usage is not None:
                            tracker.prompt_tokens += int(getattr(usage, "input_tokens", 0) or 0)
                            tracker.completion_tokens += int(getattr(usage, "output_tokens", 0) or 0)
                            od = getattr(usage, "output_tokens_details", None)
                            tracker.reasoning_tokens += int(getattr(od, "reasoning_tokens", 0) or 0) if od else 0
                        else:
                            tracker.estimated_calls += 1
                    if not text.strip():
                        raise RuntimeError(f"Empty content returned by {model}")
                    return text
                finally:
                    http_client.close()
            else:
                client = openai.OpenAI(api_key=creds["api_key"], base_url=creds["base_url"], timeout=timeout)
                stream = client.chat.completions.create(
                    model=model,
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
                        tracker.reasoning_tokens += int(getattr(details, "reasoning_tokens", 0) or 0) if details else 0
                    else:
                        tracker.estimated_calls += 1
                if not text.strip():
                    raise RuntimeError(f"Empty content returned by {model}")
                return text
        except Exception as exc:
            last_err = exc
            if attempt + 1 < max_retries:
                _retry_sleep(attempt)
    raise RuntimeError(f"call_llm({model}) failed after {max_retries} attempts: {last_err}") from last_err


# ---------------------------------------------------------------------------
# Docker & Task Metadata Helpers
# ---------------------------------------------------------------------------

def docker_start(
    image: str,
    *,
    network: str = "none",
    mounts: list[tuple[Path, str, str]] | None = None,
    sleep_secs: int = 3600,
) -> str:
    cmd = ["docker", "run", "-d", "--rm", "--label", CONTAINER_LABEL, "--network", network, "-w", "/app"]
    for src, dst, mode in mounts or []:
        cmd.extend(["-v", f"{src}:{dst}:{mode}"])
    cmd.extend([image, "sleep", f"{sleep_secs}s"])
    return subprocess.run(cmd, check=True, text=True, capture_output=True).stdout.strip()


def apply_patch_file(cid: str, patch_path: Path, slug: str) -> None:
    rbp.docker_cp_to(cid, patch_path, "/tmp/apply_target.patch")
    cmd = (
        "git config --global --add safe.directory /app && "
        "(git apply --whitespace=nowarn /tmp/apply_target.patch "
        "|| git apply --whitespace=nowarn --exclude='=*' /tmp/apply_target.patch "
        "|| git apply --whitespace=nowarn --reject /tmp/apply_target.patch "
        "|| patch -p1 -N --batch < /tmp/apply_target.patch); "
        "rc=$?; rm -f /tmp/apply_target.patch; exit $rc"
    )
    r = rbp.docker_exec(cid, cmd)
    if r.returncode != 0:
        raise RuntimeError(f"Patch apply failed for {slug}: rc={r.returncode}\n{r.stdout[:1000]}")


def infer_target_src_files(patch_text: str, max_files: int = 5) -> tuple[str, tuple[str, ...]]:
    """Extract top modified non-test .py files and primary package directory from unified diff."""
    file_sizes: list[tuple[int, str]] = []
    cur_file: str | None = None
    cur_lines = 0
    for line in patch_text.splitlines():
        m = re.match(r"^diff --git a/(.+?) b/(.+?)$", line)
        if m:
            if cur_file:
                file_sizes.append((cur_lines, cur_file))
            cur_file = m.group(2)
            cur_lines = 0
        elif cur_file is not None:
            cur_lines += 1
    if cur_file:
        file_sizes.append((cur_lines, cur_file))

    src_files: list[str] = []
    for _, fp in sorted(file_sizes, reverse=True):
        if not fp.endswith(".py"):
            continue
        low = fp.lower()
        parts = Path(fp).parts
        if any(p in ("tests", "test", "testing", "benchmarks", "examples", "docs") for p in parts):
            continue
        if Path(fp).name.startswith("test_") or Path(fp).name.endswith("_test.py") or Path(fp).name in ("conftest.py", "setup.py"):
            continue
        if fp not in src_files:
            src_files.append(fp)
    if not src_files:
        for _, fp in sorted(file_sizes, reverse=True):
            if fp.endswith(".py") and fp not in src_files:
                src_files.append(fp)
    chosen = tuple(src_files[:max_files])
    if chosen:
        p0 = Path(chosen[0]).parts
        pkg_dir = p0[0] if len(p0) > 1 else "."
        if pkg_dir == "src" and len(p0) > 2:
            pkg_dir = f"src/{p0[1]}"
    else:
        pkg_dir = "."
    return pkg_dir, chosen


def discover_existing_test_files(cid: str, target_src_files: tuple[str, ...], limit: int = 2) -> list[str]:
    """Find up to `limit` relevant existing pytest files in /app for API/fixture grounding."""
    stems = [Path(f).stem for f in target_src_files if Path(f).stem not in ("__init__", "utils", "common")]
    r = rbp.docker_exec(
        cid,
        "find tests test -maxdepth 4 -type f -name 'test_*.py' 2>/dev/null | sort | head -n 200",
    )
    all_tests = [l.strip() for l in r.stdout.splitlines() if l.strip()]
    if not all_tests:
        return []
    scored: list[tuple[int, str]] = []
    for tf in all_tests:
        tlow = tf.lower()
        score = sum(3 for st in stems if st.lower() in tlow)
        scored.append((score, tf))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [tf for _, tf in scored[:limit]]


def evaluate_pytest_on_gold(item: dict[str, Any], test_file: Path, buggy_failed_tests: list[str]) -> dict[str, Any] | None:
    """For DeepSWE tasks with gold solution.patch, run pytest on c_gold to get exact F2P exposure."""
    gold_path_str = item.get("gold_patch_path")
    if not gold_path_str or not buggy_failed_tests:
        return None
    gold_path = Path(gold_path_str)
    if not gold_path.is_file():
        return None
    cid_gold = docker_start(item["image"], sleep_secs=600)
    env = {"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        apply_patch_file(cid_gold, gold_path, f"{item['slug']}(gold)")
        rbp.docker_cp_to(cid_gold, test_file, f"/tmp/{test_file.name}")
        rg = rbp.docker_exec(cid_gold, f"python3 -m pytest -v /tmp/{test_file.name}", env=env, timeout=120)
        parsed_gold = rbp.parse_pytest_counts(rg.stdout)
        gold_failed = set(parsed_gold.get("failed_tests") or [])
        buggy_failed = set(buggy_failed_tests)
        true_exposed = sorted(buggy_failed - gold_failed) if rg.returncode in (0, 1) and parsed_gold.get("errors", 0) == 0 else []
        false_positives = sorted(buggy_failed & gold_failed)
        return {
            "gold_rc": rg.returncode,
            "gold_counts": parsed_gold,
            "true_exposed_tests": true_exposed,
            "false_positive_tests": false_positives,
            "exposed_true_bug": len(true_exposed) > 0,
            "gold_stdout_tail": rg.stdout[-2500:],
        }
    finally:
        rbp.docker_rm(cid_gold)


# ---------------------------------------------------------------------------
# Baseline 1: Testora-SpecOracle
# ---------------------------------------------------------------------------

def run_testora_spec_oracle_item(item: dict[str, Any], out_dir: Path, classify_workers: int = 6) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    model = item["model"]
    tracker = rbp.TokenTracker()
    tracker_lock = threading.Lock()

    instruction = Path(item["instruction_path"]).read_text(encoding="utf-8")
    patch_text = Path(item["patch_path"]).read_text(encoding="utf-8", errors="replace")
    pkg_dir, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = rbp.extract_patch_hunks(patch_text, target_src_files, max_chars=12000) if target_src_files else patch_text[:12000]
    futs = rtp.extract_modified_functions(patch_text) or list(target_src_files)

    def _call(prompt: str, temperature: float = 1.0) -> str:
        lt = rbp.TokenTracker()
        txt = call_llm(model, prompt, temperature=temperature, tracker=lt)
        with tracker_lock:
            tracker.calls += lt.calls
            tracker.prompt_tokens += lt.prompt_tokens
            tracker.completion_tokens += lt.completion_tokens
            tracker.reasoning_tokens += lt.reasoning_tokens
            tracker.estimated_calls += lt.estimated_calls
        return txt

    cid_base = docker_start(item["image"], sleep_secs=3600)
    cid_buggy = docker_start(item["image"], sleep_secs=3600)
    py_env = {"PYTHONPATH": "/app", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        apply_patch_file(cid_buggy, Path(item["patch_path"]), item["slug"])

        # Stage 1: Generate 20 examples
        gen_prompt = rtso._SPEC_TEST_GEN_TEMPLATE.format(
            project_name=pkg_dir,
            specification=instruction[:9000],
            diff=diff_excerpt,
            fut_qualified_names=", ".join(futs[:25]),
        )
        raw_gen = _call(gen_prompt, temperature=1.0)
        (out_dir / "raw_generator_response.txt").write_text(raw_gen, encoding="utf-8")
        parser_helper = RegressionTestGeneratorPromptV2(pkg_dir, futs[:25], diff_excerpt)
        examples = parser_helper.parse_answer([raw_gen])

        # Stage 2: Execute on c_base & c_buggy (+ UndefinedRefsFixingPrompt on NameError)
        candidates: list[dict[str, Any]] = []
        skipped_setup: list[dict[str, Any]] = []
        n_fixed_undef = 0
        for idx, code in enumerate(examples, 1):
            ex_file = out_dir / f"example_{idx:02d}.py"
            ex_file.write_text(code, encoding="utf-8")
            rbp.docker_cp_to(cid_base, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
            rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
            rc_old, out_old = rtso._exec_example(cid_base, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)
            rc_new, out_new = rtso._exec_example(cid_buggy, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)

            undef_names = sorted(set(re.findall(r"NameError: name '([^']+)' is not defined", out_new))) if rc_new != 0 else []
            if undef_names:
                fix_obj = UndefinedRefsFixingPrompt(code, undef_names)
                raw_fix = _call(fix_obj.create_prompt(), temperature=1.0)
                fixed_code = fix_obj.parse_answer(raw_fix)
                if fixed_code.strip():
                    code = fixed_code
                    n_fixed_undef += 1
                    ex_file.write_text(code, encoding="utf-8")
                    rbp.docker_cp_to(cid_base, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rc_old, out_old = rtso._exec_example(cid_base, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)
                    rc_new, out_new = rtso._exec_example(cid_buggy, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)

            skip_reason = rtso._is_test_setup_crash(rc_new, out_new, pkg_dir)
            if skip_reason is not None:
                skipped_setup.append({"index": idx, "reason": skip_reason})
                continue

            differs = (rc_old != rc_new) or (out_old.strip() != out_new.strip())
            candidates.append({
                "index": idx,
                "rc_old": rc_old,
                "rc_new": rc_new,
                "differs": differs,
                "old_output": f"[rc={rc_old}]\n{out_old[:3000]}",
                "new_output": f"[rc={rc_new}]\n{out_new[:3000]}",
                "code": code,
            })

        # Stage 3: Concurrent Spec-Oracle V7 classification
        spec_for_cls = instruction[:12000]
        diff_for_cls = diff_excerpt[:10000]

        def _classify_one(row: dict[str, Any]) -> dict[str, Any]:
            cls_prompt = rtso._SPEC_ORACLE_CLASSIFICATION_TEMPLATE.format(
                project_name=pkg_dir,
                fut_qualified_names=", ".join(futs[:25]),
                specification=spec_for_cls,
                diff=diff_for_cls,
                test_code=row["code"],
                old_output=row["old_output"],
                new_output=row["new_output"],
            )
            raw_cls = _call(cls_prompt, temperature=1.0)
            parsed = rtso._parse_spec_oracle_json(raw_cls)
            parse_err = bool(parsed.get("parse_error"))
            a1 = str(parsed.get("answer1", "")).lower().strip()
            a2 = str(parsed.get("answer2", "")).lower().strip()
            a3 = str(parsed.get("answer3", "")).lower().strip()
            a4 = str(parsed.get("answer4", "")).lower().strip()
            a5 = str(parsed.get("answer5", "")).lower().strip()
            is_bug = (
                not parse_err
                and a1 == "noteworthy"
                and a2 == "deterministic"
                and a3 == "in-scope"
                and a4 == "legal"
                and a5 == "spec-violation"
            )
            return {
                "index": row["index"],
                "rc_old": row["rc_old"],
                "rc_new": row["rc_new"],
                "differs": row["differs"],
                "parse_error": parse_err,
                "answers": {"a1": a1, "a2": a2, "a3": a3, "a4": a4, "a5": a5},
                "flagged_spec_violation": is_bug,
                "thoughts": str(parsed.get("thoughts", ""))[:1500],
                "old_output": row["old_output"][:800],
                "new_output": row["new_output"][:800],
            }

        classifications: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=max(1, classify_workers)) as pool:
            futs_cls = [pool.submit(_classify_one, row) for row in candidates]
            for f in as_completed(futs_cls):
                classifications.append(f.result())
        classifications.sort(key=lambda c: c["index"])

        flagged = [c for c in classifications if c["flagged_spec_violation"]]

        # Optional automated gold-patch divergence check on DeepSWE for flagged examples
        gold_checks: list[dict[str, Any]] = []
        gold_path_str = item.get("gold_patch_path")
        if flagged and gold_path_str and Path(gold_path_str).is_file():
            cid_gold = docker_start(item["image"], sleep_secs=600)
            try:
                apply_patch_file(cid_gold, Path(gold_path_str), f"{item['slug']}(gold)")
                for fc in flagged:
                    idx = fc["index"]
                    ex_file = out_dir / f"example_{idx:02d}.py"
                    rbp.docker_cp_to(cid_gold, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rc_gold, out_gold = rtso._exec_example(cid_gold, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)
                    gold_out_fmt = f"[rc={rc_gold}]\n{out_gold[:3000]}"
                    orig_row = next(r for r in candidates if r["index"] == idx)
                    diverges = (orig_row["rc_new"] != rc_gold) or (orig_row["new_output"].strip() != gold_out_fmt.strip())
                    gold_checks.append({
                        "index": idx,
                        "rc_buggy": orig_row["rc_new"],
                        "rc_gold": rc_gold,
                        "gold_diverges": diverges,
                        "gold_output": gold_out_fmt[:800],
                    })
            finally:
                rbp.docker_rm(cid_gold)

        (out_dir / "classifications.json").write_text(json.dumps(classifications, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if gold_checks:
            (out_dir / "gold_checks.json").write_text(json.dumps(gold_checks, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        n_parse_err = sum(1 for c in classifications if c["parse_error"])
        res = {
            "baseline": "testora_spec_oracle",
            "id": item["id"],
            "benchmark": item["benchmark"],
            "model": model,
            "slug": item["slug"],
            "duration_s": round(time.time() - t0, 2),
            "pkg_dir": pkg_dir,
            "target_src_files": list(target_src_files),
            "n_generated_examples": len(examples),
            "n_fixed_undefined_refs": n_fixed_undef,
            "n_skipped_setup": len(skipped_setup),
            "n_classified": len(classifications),
            "n_json_parse_errors": n_parse_err,
            "n_flagged_spec_violations": len(flagged),
            "flagged_indices": [c["index"] for c in flagged],
            "gold_checks": gold_checks,
            "n_gold_divergent_flagged": sum(1 for g in gold_checks if g["gold_diverges"]),
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid_base)
        rbp.docker_rm(cid_buggy)


# ---------------------------------------------------------------------------
# Baseline 2: Traj-CombPrompt (mini-swe-agent trajectory continuation, 20 steps)
# ---------------------------------------------------------------------------

class MultiModelMiniAdapter:
    """mini-swe-agent 2.4.6 model adapter supporting chat.completions (DeepSeek/GLM) and Responses API (gpt-6-luna)."""

    def __init__(self, model: str, tracker: rbp.TokenTracker, timeout: int = 600) -> None:
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL
        from minisweagent.models.utils.actions_toolcall_response import BASH_TOOL_RESPONSE_API

        self.model_name = model
        self.creds = get_model_creds(model)
        self.tracker = tracker
        self.timeout = timeout
        self.bash_tool = BASH_TOOL
        self.bash_tool_resp = BASH_TOOL_RESPONSE_API
        self.cost = 0.0
        self.n_calls = 0

    def _clean_chat_messages(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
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

    def _clean_responses_input(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role in ("system", "user"):
                items.append({"role": role, "content": m.get("content") or ""})
            elif role == "assistant":
                if m.get("content"):
                    items.append({"role": "assistant", "content": m["content"]})
                for tc in (m.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    items.append({
                        "type": "function_call",
                        "call_id": tc.get("id") or "call_0",
                        "name": fn.get("name") or "bash",
                        "arguments": fn.get("arguments") if isinstance(fn.get("arguments"), str) else json.dumps(fn.get("arguments") or {}),
                    })
            elif role == "tool":
                items.append({
                    "type": "function_call_output",
                    "call_id": m.get("tool_call_id") or "call_0",
                    "output": m.get("content") or "",
                })
        return items

    def query(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        import httpx
        import openai
        from minisweagent.models.utils.actions_toolcall import parse_toolcall_actions

        last_err: Exception | None = None
        for attempt in range(4):
            try:
                if self.creds["api_type"] == "responses":
                    http_client = httpx.Client(proxy=self.creds["proxy"], timeout=self.timeout)
                    try:
                        client = openai.OpenAI(api_key=self.creds["api_key"], http_client=http_client, timeout=self.timeout)
                        stream = client.responses.create(
                            model=self.model_name,
                            input=self._clean_responses_input(messages),
                            tools=[self.bash_tool_resp],
                            stream=True,
                        )
                        final_resp = None
                        for ev in stream:
                            et = str(getattr(ev, "type", ""))
                            if et == "response.completed":
                                final_resp = getattr(ev, "response", None)
                            elif et == "response.failed":
                                raise RuntimeError(f"Responses stream failed: {ev}")
                        if final_resp is None:
                            raise RuntimeError("Responses stream ended without response.completed")
                        self.n_calls += 1
                        usage = getattr(final_resp, "usage", None)
                        self.tracker.calls += 1
                        if usage is not None:
                            self.tracker.prompt_tokens += int(getattr(usage, "input_tokens", 0) or 0)
                            self.tracker.completion_tokens += int(getattr(usage, "output_tokens", 0) or 0)
                            od = getattr(usage, "output_tokens_details", None)
                            self.tracker.reasoning_tokens += int(getattr(od, "reasoning_tokens", 0) or 0) if od else 0
                        text_parts: list[str] = []
                        tool_calls_out: list[dict[str, Any]] = []
                        fake_tcs = []
                        for item in (getattr(final_resp, "output", None) or []):
                            itype = getattr(item, "type", None)
                            if itype == "message":
                                for c in (getattr(item, "content", None) or []):
                                    t = getattr(c, "text", None)
                                    if t:
                                        text_parts.append(t)
                            elif itype == "function_call":
                                cid_val = getattr(item, "call_id", None) or getattr(item, "id", "call_0")
                                name_val = getattr(item, "name", "bash")
                                args_val = getattr(item, "arguments", "{}")
                                tool_calls_out.append({
                                    "id": cid_val,
                                    "type": "function",
                                    "function": {"name": name_val, "arguments": args_val},
                                })
                                fake_tcs.append(type("TC", (), {
                                    "id": cid_val,
                                    "function": type("FN", (), {"name": name_val, "arguments": args_val})(),
                                })())
                        actions = parse_toolcall_actions(
                            fake_tcs,
                            format_error_template=rsbp._MSWEA_FORMAT_ERR_TEMPLATE,
                            template_kwargs={"finish_reason": getattr(final_resp, "status", "completed")},
                        )
                        return {
                            "role": "assistant",
                            "content": "\n".join(text_parts),
                            "tool_calls": tool_calls_out,
                            "extra": {"actions": actions, "cost": 0.0, "finish_reason": getattr(final_resp, "status", "completed")},
                        }
                    finally:
                        http_client.close()
                else:
                    client = openai.OpenAI(api_key=self.creds["api_key"], base_url=self.creds["base_url"], timeout=self.timeout)
                    resp = client.chat.completions.create(
                        model=self.model_name,
                        messages=self._clean_chat_messages(messages),
                        tools=[self.bash_tool],
                        temperature=0.0,
                        max_tokens=16384,
                    )
                    self.n_calls += 1
                    rsbp.record_usage(self.tracker, resp.usage)
                    msg = resp.choices[0].message
                    finish_reason = resp.choices[0].finish_reason
                    actions = parse_toolcall_actions(
                        msg.tool_calls or [],
                        format_error_template=rsbp._MSWEA_FORMAT_ERR_TEMPLATE,
                        template_kwargs={"finish_reason": finish_reason},
                    )
                    return {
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
            except Exception as exc:
                last_err = exc
                if attempt + 1 < 4:
                    _retry_sleep(attempt)
        raise RuntimeError(f"MultiModelMiniAdapter({self.model_name}) failed: {last_err}") from last_err

    def format_message(self, **kwargs: Any) -> dict[str, Any]:
        return dict(kwargs)

    def format_observation_messages(
        self, message: dict[str, Any], outputs: list[dict[str, Any]], template_vars: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

        trimmed = []
        for o in outputs:
            txt = str(o.get("output") or "")
            if len(txt) > 8000:
                txt = txt[:3500] + "\n...[truncated]...\n" + txt[-3500:]
            trimmed.append({**o, "output": txt})
        return format_toolcall_observation_messages(
            actions=message.get("extra", {}).get("actions", []),
            outputs=trimmed,
            observation_template=rsbp._MSWEA_OBS_TEMPLATE,
            template_vars=template_vars or {},
        )

    def serialize(self) -> dict[str, Any]:
        return {"model_name": self.model_name, "n_calls": self.n_calls}

    def get_template_vars(self) -> dict[str, Any]:
        return {"n_model_calls": self.n_calls, "model_cost": self.cost}


def run_traj_comb_prompt_item(item: dict[str, Any], out_dir: Path, step_limit: int = 20) -> dict[str, Any]:
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.exceptions import FormatError, InterruptAgentFlow

    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    model_name = item["model"]
    tracker = rbp.TokenTracker()
    history_msgs, total_hist_turns, kept_hist_turns = rsbp.load_atif_pre_submission_messages(Path(item["trajectory_path"]))

    env = DockerEnvironment(
        image=item["image"],
        cwd="/app",
        env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=90,
        container_timeout="2h",
        run_args=[
            "--rm",
            "--network", "none",
            "--label", CONTAINER_LABEL,
            "-v", f"{rbp.COVERUP_ROOT}:/opt/coverup:ro",
        ],
    )
    try:
        cid = env.container_id
        apply_patch_file(cid, Path(item["patch_path"]), item["slug"])
        diff_before = rbp.docker_exec(cid, "git diff --stat").stdout

        model = MultiModelMiniAdapter(model_name, tracker=tracker, timeout=600)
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
        agent.add_messages({"role": "user", "content": rsbp._MINISWE_APPEND_PROMPT})

        while True:
            try:
                agent.step()
                agent.n_consecutive_format_errors = 0
            except FormatError as e:
                agent.n_consecutive_format_errors += 1
                if 0 < agent.config.max_consecutive_format_errors <= agent.n_consecutive_format_errors:
                    agent.add_messages(*e.messages, {"role": "exit", "content": "FormatErrorLimit", "extra": {"exit_status": "FormatErrorLimit"}})
                    break
                agent.add_messages(*e.messages)
            except InterruptAgentFlow as e:
                agent.add_messages(*e.messages)
                break
            except Exception as e:
                agent.add_messages({"role": "exit", "content": str(e), "extra": {"exit_status": type(e).__name__}})
                break
        agent.save(out_dir / "miniswe_continuation.trajectory.json")
        exit_status = (agent.messages[-1].get("extra") or {}).get("exit_status", "Unknown")

        diff_after = rbp.docker_exec(cid, "git diff --stat").stdout
        repo_modified_by_agent = (diff_before != diff_after)

        test_code = rbp.docker_exec(cid, "cat /tmp/test_vanilla_comb.py 2>/dev/null || true").stdout
        test_file = out_dir / "test_vanilla_comb.py"
        test_file.write_text(test_code, encoding="utf-8")

        pytest_out = ""
        pytest_rc = None
        if test_code.strip():
            rp = rbp.docker_exec(
                cid,
                "python3 -m pytest -v /tmp/test_vanilla_comb.py",
                env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=120,
            )
            pytest_out = rp.stdout
            pytest_rc = rp.returncode
            (out_dir / "pytest_on_buggy.txt").write_text(pytest_out, encoding="utf-8")

        parsed = rbp.parse_pytest_counts(pytest_out) if pytest_out else {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failed_tests": []}
    finally:
        env.cleanup()

    gold_eval = evaluate_pytest_on_gold(item, test_file, parsed.get("failed_tests") or []) if test_code.strip() else None
    res = {
        "baseline": "traj_comb_prompt",
        "id": item["id"],
        "benchmark": item["benchmark"],
        "model": model_name,
        "slug": item["slug"],
        "duration_s": round(time.time() - t0, 2),
        "exit_status": exit_status,
        "history_turns_total": total_hist_turns,
        "history_turns_kept": kept_hist_turns,
        "continuation_steps": model.n_calls,
        "repo_modified_by_agent": repo_modified_by_agent,
        "test_file_bytes": len(test_code.encode("utf-8")),
        "pytest_on_buggy_rc": pytest_rc,
        "pytest_counts": parsed,
        "gold_eval": gold_eval,
        "token_usage": tracker.as_dict(),
    }
    (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return res


# ---------------------------------------------------------------------------
# Baseline 3: LLM+ACTS (Grounded + <=2 Execution Repair Rounds)
# ---------------------------------------------------------------------------

def run_llm_acts_item(item: dict[str, Any], out_dir: Path, max_repairs: int = 2) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    model = item["model"]
    tracker = rbp.TokenTracker()
    instruction = Path(item["instruction_path"]).read_text(encoding="utf-8")
    patch_text = Path(item["patch_path"]).read_text(encoding="utf-8", errors="replace")
    pkg_dir, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = rbp.extract_patch_hunks(patch_text, target_src_files) if target_src_files else patch_text[:10000]

    cid = docker_start(
        item["image"],
        mounts=[(rbp.COVERUP_ROOT, "/opt/coverup", "ro")],
        sleep_secs=3600,
    )
    env = {"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}
    test_file = out_dir / "test_llm_acts.py"
    parsed = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failed_tests": []}
    try:
        apply_patch_file(cid, Path(item["patch_path"]), item["slug"])

        ctx_parts: list[str] = []
        for sf in target_src_files[:3]:
            rs = rbp.docker_exec(cid, f"head -c 4000 {shlex.quote(sf)}")
            if rs.returncode == 0 and rs.stdout.strip():
                ctx_parts.append(f"=== {sf} (post-patch head) ===\n{rs.stdout}")
        source_ctx = "\n\n".join(ctx_parts)

        existing_tests = discover_existing_test_files(cid, target_src_files, limit=2)
        test_parts: list[str] = []
        for tf in existing_tests:
            rt = rbp.docker_exec(cid, f"head -c 4000 {shlex.quote(tf)} 2>/dev/null")
            if rt.returncode == 0 and rt.stdout.strip():
                test_parts.append(f"=== {tf} (head) ===\n{rt.stdout}")
        test_ctx = "\n\n".join(test_parts)

        model_path = out_dir / "model.txt"
        csv_path = out_dir / "covering_array.csv"
        acts_ok = False
        acts_err = ""
        for ipm_try in range(2):
            ipm_prompt = rbp._ACTS_MODEL_PROMPT.format(instruction=instruction[:6000], patch_diff=diff_excerpt)
            if ipm_try > 0:
                ipm_prompt += f"\n\nPrevious ACTS parse error (fix syntax strictly):\n{acts_err[:800]}"
            ipm_raw = call_llm(model, ipm_prompt, temperature=0.0, tracker=tracker)
            ipm_text = rbp.strip_code_fences(ipm_raw, lang="ini")
            model_path.write_text(ipm_text + "\n", encoding="utf-8")
            ra = subprocess.run(
                ["java", "-Ddoi=2", "-Dalgo=ipog", "-Doutput=csv", "-jar", str(rbp.ACTS_JAR), str(model_path), str(csv_path)],
                text=True, capture_output=True, timeout=60,
            )
            (out_dir / "acts_stdout.txt").write_text(ra.stdout + "\n" + ra.stderr, encoding="utf-8")
            if ra.returncode == 0 and csv_path.is_file() and csv_path.read_text(encoding="utf-8").strip():
                acts_ok = True
                break
            acts_err = (ra.stdout + "\n" + ra.stderr).strip()

        if not acts_ok:
            res = {
                "baseline": "llm_acts_repaired",
                "id": item["id"],
                "benchmark": item["benchmark"],
                "model": model,
                "slug": item["slug"],
                "duration_s": round(time.time() - t0, 2),
                "acts_ok": False,
                "acts_error": acts_err[:1000],
                "pytest_counts": parsed,
                "gold_eval": None,
                "token_usage": tracker.as_dict(),
            }
            (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return res

        csv_text = csv_path.read_text(encoding="utf-8")
        ca_rows = [l for l in csv_text.splitlines() if l.strip() and not l.startswith("#")]
        ca_subset_lines = ca_rows[:13]
        ca_subset_text = "\n".join(ca_subset_lines)

        test_code = rbp.strip_code_fences(
            call_llm(
                model,
                rsbp._ACTS_GROUNDED_TEST_PROMPT.format(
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
        rp_stdout = ""
        rp_rc = -1
        for round_idx in range(max_repairs + 1):
            test_file.write_text(test_code + "\n", encoding="utf-8")
            rbp.docker_cp_to(cid, test_file, "/tmp/test_llm_acts.py")
            rp = rbp.docker_exec(cid, "python3 -m pytest -v /tmp/test_llm_acts.py", env=env, timeout=120)
            rp_stdout = rp.stdout
            rp_rc = rp.returncode
            parsed = rbp.parse_pytest_counts(rp_stdout)
            has_setup_err = bool(rsbp._SETUP_ERROR_RE.search(rp_stdout))
            repair_history.append({
                "round": round_idx,
                "rc": rp_rc,
                "pytest_counts": parsed,
                "has_setup_error": has_setup_err,
            })
            if rp_rc == 0 or not has_setup_err or round_idx == max_repairs:
                break
            repaired = rbp.strip_code_fences(
                call_llm(
                    model,
                    rsbp._ACTS_REPAIR_PROMPT.format(
                        test_code=test_code,
                        pytest_out=rp_stdout[-6000:],
                        test_ctx=test_ctx[:5000],
                    ),
                    temperature=0.0,
                    tracker=tracker,
                ),
                lang="python",
            )
            if repaired.strip():
                test_code = repaired

        (out_dir / "pytest_on_buggy.txt").write_text(rp_stdout, encoding="utf-8")
        (out_dir / "repair_history.json").write_text(json.dumps(repair_history, indent=2) + "\n", encoding="utf-8")
    finally:
        rbp.docker_rm(cid)

    gold_eval = evaluate_pytest_on_gold(item, test_file, parsed.get("failed_tests") or [])
    res = {
        "baseline": "llm_acts_repaired",
        "id": item["id"],
        "benchmark": item["benchmark"],
        "model": model,
        "slug": item["slug"],
        "duration_s": round(time.time() - t0, 2),
        "acts_ok": True,
        "covering_array_rows": max(0, len(ca_rows) - 1),
        "instantiated_rows": max(0, len(ca_subset_lines) - 1),
        "repair_rounds": len(repair_history) - 1,
        "pytest_on_buggy_rc": rp_rc,
        "pytest_counts": parsed,
        "gold_eval": gold_eval,
        "token_usage": tracker.as_dict(),
    }
    (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return res


# ---------------------------------------------------------------------------
# Baseline 4: CoverUp (FSE 2025, 480s cap)
# ---------------------------------------------------------------------------

_COVERUP_BOOTSTRAP_3MODELS = """import os, sys
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
sys.path.insert(0, "/opt/coverup/repo/src")
if "/opt/coverup/.venv/lib/python3.12/site-packages" not in sys.path:
    sys.path.append("/opt/coverup/.venv/lib/python3.12/site-packages")
import litellm
_MODEL_SPEC = {
    "max_tokens": 16384,
    "max_input_tokens": 200000,
    "input_cost_per_token": 0.0,
    "output_cost_per_token": 0.0,
    "litellm_provider": "openai",
    "mode": "chat",
    "supports_function_calling": True,
}
litellm.register_model({
    "openai/glm-5.3-flash": _MODEL_SPEC,
    "glm-5.3-flash": _MODEL_SPEC,
    "openai/deepseek-v4-flash": _MODEL_SPEC,
    "deepseek-v4-flash": _MODEL_SPEC,
})
from coverup.coverup import main
sys.exit(main())
"""


def parse_coverup_usage_robust(log_path: Path) -> dict[str, int]:
    """Brace-balanced JSON extractor for CoverUp log usage blocks (handles arbitrary nesting)."""
    if not log_path.is_file():
        return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0}
    txt = log_path.read_text(encoding="utf-8", errors="replace")
    calls = pt = ct = rt = 0
    pos = 0
    needle = '"usage": {'
    while True:
        idx = txt.find(needle, pos)
        if idx < 0:
            break
        start = idx + len('"usage": ')
        depth = 0
        end = -1
        for i in range(start, min(len(txt), start + 4000)):
            ch = txt[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end > start:
            try:
                u = json.loads(txt[start:end])
                calls += 1
                pt += int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
                ct += int(u.get("completion_tokens") or u.get("output_tokens") or 0)
                cd = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
                rt += int(cd.get("reasoning_tokens") or 0)
            except Exception:
                pass
            pos = end
        else:
            pos = start + 1
    return {"calls": calls, "prompt_tokens": pt, "completion_tokens": ct, "reasoning_tokens": rt}


def run_coverup_item(item: dict[str, Any], out_dir: Path, timeout_s: int = 480) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    gen_dir = out_dir / "generated_tests"
    gen_dir.mkdir(exist_ok=True)
    t0 = time.time()
    model = item["model"]
    creds = get_model_creds(model)
    patch_text = Path(item["patch_path"]).read_text(encoding="utf-8", errors="replace")
    pkg_dir, target_src_files = infer_target_src_files(patch_text, max_files=2)

    cid = docker_start(
        item["image"],
        network="host",
        mounts=[(rbp.COVERUP_ROOT, "/opt/coverup", "ro"), (out_dir, "/out", "rw")],
        sleep_secs=timeout_s + 420,
    )
    gen_paths: list[str] = []
    parsed = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0, "failed_tests": []}
    try:
        apply_patch_file(cid, Path(item["patch_path"]), item["slug"])
        rbp.docker_cp_text(cid, _COVERUP_BOOTSTRAP_3MODELS, "/tmp/run_coverup.py")

        # Use a clean empty test dir so CoverUp focuses strictly on target_src_files without hanging on huge suites
        tests_dir_eff = "/tmp/coverup_empty_tests"
        rbp.docker_exec(cid, f"rm -rf {tests_dir_eff} && mkdir -p {tests_dir_eff}")

        src_args = " ".join(shlex.quote(f) for f in target_src_files)
        env: dict[str, str] = {
            "OPENAI_API_KEY": str(creds["api_key"]),
            "PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if creds["base_url"]:
            env["OPENAI_API_BASE"] = str(creds["base_url"])
            env["OPENAI_BASE_URL"] = str(creds["base_url"])
        if creds["proxy"]:
            for pk in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                env[pk] = str(creds["proxy"])

        pytest_args = "-W ignore::pytest.PytestAssertRewriteWarning -W ignore::pytest.PytestUnraisableExceptionWarning"
        cmd = (
            f"python3 /tmp/run_coverup.py "
            f"--package-dir {shlex.quote(pkg_dir)} "
            f"--tests-dir {shlex.quote(tests_dir_eff)} "
            f"--prefix coverup_pilot "
            f"--model openai/{shlex.quote(model)} "
            f"--max-attempts 1 --max-concurrency 2 --no-checkpoint --no-isolate-tests --disable-failing "
            f"--pytest-args {shlex.quote(pytest_args)} "
            f"--log-file /out/coverup.log "
            f"{src_args}"
        )
        timed_out = False
        try:
            r = rbp.docker_exec(cid, cmd, env=env, timeout=timeout_s)
            stdout = r.stdout
            rc = r.returncode
        except subprocess.TimeoutExpired as te:
            timed_out = True
            stdout = (te.stdout or "") if isinstance(te.stdout, str) else ((te.stdout or b"").decode("utf-8", "replace"))
            rc = -1

        (out_dir / "coverup_stdout.txt").write_text(stdout, encoding="utf-8")
        r_list = rbp.docker_exec(cid, f"find {tests_dir_eff} -maxdepth 3 -name 'test_coverup_pilot*.py'")
        gen_paths = [l.strip() for l in r_list.stdout.splitlines() if l.strip().endswith(".py")]
        for gp in gen_paths:
            rbp.docker_exec(cid, f"cp {shlex.quote(gp)} /out/generated_tests/")

        pytest_out = ""
        pytest_rc = None
        if gen_paths:
            gp_args = " ".join(shlex.quote(p) for p in gen_paths)
            rp = rbp.docker_exec(
                cid,
                f"python3 -m pytest -v {gp_args}",
                env={"PYTHONPATH": "/app:/opt/coverup/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"},
                timeout=120,
            )
            pytest_out = rp.stdout
            pytest_rc = rp.returncode
            (out_dir / "pytest_on_buggy.txt").write_text(pytest_out, encoding="utf-8")
            parsed = rbp.parse_pytest_counts(pytest_out)

        cov_matches = re.findall(r"Measuring coverage\.\.\.\s+([0-9.]+%)", stdout)
        stat_matches = re.findall(r"G=(\d+),\s*F=(\d+),\s*U=(\d+)", stdout)
        res = {
            "baseline": "coverup",
            "id": item["id"],
            "benchmark": item["benchmark"],
            "model": model,
            "slug": item["slug"],
            "duration_s": round(time.time() - t0, 2),
            "pkg_dir": pkg_dir,
            "target_src_files": list(target_src_files),
            "returncode": rc,
            "timed_out": timed_out,
            "coverage_progression": cov_matches,
            "coverup_segment_stats": stat_matches[-1] if stat_matches else None,
            "generated_test_files": [Path(p).name for p in gen_paths],
            "pytest_on_buggy_rc": pytest_rc,
            "pytest_counts": parsed,
            "gold_eval": None,
            "token_usage": parse_coverup_usage_robust(out_dir / "coverup.log"),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid)


# ---------------------------------------------------------------------------
# Dispatcher & Aggregator
# ---------------------------------------------------------------------------

def run_job(item: dict[str, Any], baseline: str, out_root: Path, resume: bool) -> dict[str, Any]:
    out_dir = out_root / "runs" / item["id"] / baseline
    summary_path = out_dir / "summary.json"
    if resume and summary_path.is_file():
        try:
            existing = json.loads(summary_path.read_text(encoding="utf-8"))
            if "error" not in existing:
                return existing
        except Exception:
            pass
    try:
        if baseline == "testora_spec_oracle":
            res = run_testora_spec_oracle_item(item, out_dir)
        elif baseline == "traj_comb_prompt":
            res = run_traj_comb_prompt_item(item, out_dir)
        elif baseline == "llm_acts_repaired":
            res = run_llm_acts_item(item, out_dir)
        elif baseline == "coverup":
            res = run_coverup_item(item, out_dir)
        else:
            raise ValueError(f"Unknown baseline: {baseline}")
        print(f"[DONE] {item['id']} | {baseline} | dur={res.get('duration_s')}s | tok={res.get('token_usage')}", flush=True)
        return res
    except Exception as exc:
        err_res = {
            "baseline": baseline,
            "id": item["id"],
            "benchmark": item["benchmark"],
            "model": item["model"],
            "slug": item["slug"],
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc()[-2000:],
        }
        out_dir.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(err_res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"[ERR] {item['id']} | {baseline} | {type(exc).__name__}: {exc}", flush=True)
        return err_res


def write_aggregate_summary(out_root: Path) -> None:
    runs_dir = out_root / "runs"
    rows: list[dict[str, Any]] = []
    if runs_dir.is_dir():
        for sp in sorted(runs_dir.glob("*/*/summary.json")):
            try:
                rows.append(json.loads(sp.read_text(encoding="utf-8")))
            except Exception:
                continue
    out_path = out_root / "summary_all.json"
    tmp = out_path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"updated_at": datetime.now(timezone.utc).isoformat(), "n_runs": len(rows), "rows": rows}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, out_path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--baselines", default=",".join(ALL_BASELINES))
    parser.add_argument("--models", default="gpt-6-luna,deepseek-v4-flash,glm-5.3-flash")
    parser.add_argument("--benchmarks", default="deepswe,roadmapbench")
    parser.add_argument("--limit-per-group", type=int, default=10)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    manifest: list[dict[str, Any]] = json.loads(args.manifest.read_text(encoding="utf-8"))
    baselines = [b.strip() for b in args.baselines.split(",") if b.strip()]
    models = {m.strip() for m in args.models.split(",") if m.strip()}
    benchmarks = {b.strip() for b in args.benchmarks.split(",") if b.strip()}

    # Filter manifest with per-(benchmark, model) limit
    selected: list[dict[str, Any]] = []
    counts: dict[tuple[str, str], int] = {}
    for item in manifest:
        if item["model"] not in models or item["benchmark"] not in benchmarks:
            continue
        key = (item["benchmark"], item["model"])
        if counts.get(key, 0) >= args.limit_per_group:
            continue
        counts[key] = counts.get(key, 0) + 1
        selected.append(item)

    jobs = [(item, b) for b in baselines for item in selected]
    print(f"Scheduled {len(jobs)} jobs ({len(selected)} instances x {len(baselines)} baselines), workers={args.workers}, resume={args.resume}", flush=True)

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(run_job, item, b, args.out_dir, args.resume) for item, b in jobs]
        for fut in as_completed(futs):
            fut.result()
            with SUMMARY_LOCK:
                write_aggregate_summary(args.out_dir)

    write_aggregate_summary(args.out_dir)
    print("All scheduled jobs finished.", flush=True)


if __name__ == "__main__":
    main()
