"""Four task-matched baseline implementations adhering to the uniform eval_harness contract.

Methods:
  - testora_spec_oracle : Task-adapted Testora (ICSE 2026) Spec-Oracle
  - traj_comb_prompt    : Full-trajectory mini-swe-agent continuation with step-budget reminders
  - llm_acts            : Grounded NIST ACTS 3.2 (ICST 2013) 2-way IPOG + <=2 repair rounds
  - coverup             : CoverUp (FSE 2025) coverage-guided contrast with Python version preflight
"""

from __future__ import annotations

from contextlib import nullcontext
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from eval_harness.docker_env import (
    CONTAINER_LABEL,
    DockerContainer,
    discover_existing_tests,
    evaluate_pytest_files_on_gold,
    evaluate_pytest_on_gold,
    infer_target_src_files,
    open_patched_container,
    run_generated_pytest,
    read_instance_patch_or_summary,
)
from eval_harness.llm_client import (
    GLOBAL_ENDPOINT_POOL,
    InsufficientBalanceError,
    LLMAPIError,
    LLMClient,
    _RetryableStreamError,
    get_shared_openai_client,
    is_insufficient_balance_error,
    is_insufficient_balance_text,
    retryable_api_exceptions,
)
from eval_harness.pytest_evidence import PytestRun
from eval_harness.schema import (
    ChannelSpec,
    EndpointSpec,
    GoldEvalResult,
    MethodResult,
    ModelSpec,
    TaskInstance,
    TokenUsage,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ACTS_JAR = REPO_ROOT / "vendor/baselines/acts/acts_3.2.jar"
COVERUP_ROOT = REPO_ROOT / "vendor/baselines/coverup"
TESTORA_SRC = REPO_ROOT / "vendor/baselines/testora/repo/src"

_TESTORA_IMPORT_LOCK = threading.Lock()


def _require_vendor_path(path: Path, hint: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Missing vendor dependency at '{path}'. {hint}")


def _load_testora_undef_fixer() -> Any:
    """Thread-safe import of Testora's UndefinedRefsFixingPrompt with actionable error if missing."""
    _require_vendor_path(
        TESTORA_SRC,
        "Clone Testora into vendor/baselines/testora/repo (see eval_harness/README.md).",
    )
    with _TESTORA_IMPORT_LOCK:
        src_str = str(TESTORA_SRC)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)
        from testora.prompts.UndefinedRefsFixingPrompt import UndefinedRefsFixingPrompt

        return UndefinedRefsFixingPrompt


# ---------------------------------------------------------------------------
# Shared Text & Diff Parsing Helpers
# ---------------------------------------------------------------------------

def strip_code_fences(text: str, lang: str = "") -> str:
    m = re.search(rf"```{re.escape(lang)}\s*\n(.*?)```", text, flags=re.S | re.I)
    if m:
        return m.group(1).strip()
    m = re.search(r"```[a-zA-Z0-9_-]*\s*\n(.*?)```", text, flags=re.S)
    if m:
        return m.group(1).strip()
    return text.strip()


def extract_patch_hunks(patch_text: str, target_files: tuple[str, ...], max_chars: int = 12000) -> str:
    if not target_files:
        return patch_text[:max_chars]
    target_set = set(target_files)
    sections: list[str] = []
    cur: list[str] = []
    keep = False
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            if cur and keep:
                sections.append("\n".join(cur))
            cur = [line]
            m = re.match(r"^diff --git a/(.+?) b/(.+?)$", line)
            keep = bool(m and m.group(2) in target_set)
        else:
            cur.append(line)
    if cur and keep:
        sections.append("\n".join(cur))
    joined = "\n\n".join(sections) if sections else patch_text
    return joined[:max_chars]


def extract_modified_functions(patch_text: str, limit: int = 25) -> list[str]:
    names: list[str] = []
    cur_file = ""
    for line in patch_text.splitlines():
        mf = re.match(r"^diff --git a/(.+?) b/(.+?)$", line)
        if mf:
            cur_file = mf.group(2)
            continue
        if not cur_file.endswith(".py"):
            continue
        mh = re.match(r"^@@ .*? @@\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", line)
        if mh:
            qn = f"{cur_file}:{mh.group(1)}"
            if qn not in names:
                names.append(qn)
            continue
        md = re.match(r"^\+\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", line)
        if md:
            qn = f"{cur_file}:{md.group(1)}"
            if qn not in names:
                names.append(qn)
    return names[:limit]


# ---------------------------------------------------------------------------
# 1. Testora-SpecOracle (Adapted from ICSE 2026 Testora)
# ---------------------------------------------------------------------------

_SPEC_TEST_GEN_TEMPLATE = """Developer: Begin with a concise checklist (3-7 bullets) of what you will do; keep items conceptual, not implementation-level.

Your task is to create executable Python usage examples for the {project_name} project to verify whether the candidate patch faithfully implements the specification below, including both typical usage and corner/edge cases.

## Feature Specification
{specification}

## Candidate Patch Diff
{diff}

This diff modifies the following functions/methods: {fut_qualified_names}.

Instructions:
- Use APIs and modules referenced in the specification or modified by the diff. Assume the package is installed and importable.
- Avoid using any randomly generated data or dynamic timestamps. All inputs must be fixed or deterministic.
- Generate a total of {num_examples} executable Python usage examples, each in a separate code block marked with triple backticks.
- The first half should cover standard/typical usage scenarios from the specification.
- The second half should focus on edge cases, corner conditions, error handling, and combinations of options or modes described in the specification.
- Each Python code block must be self-contained, begin with '# Example <N>: <short description>', print inputs and observable outputs, and catch expected exceptions in try/except.
"""

_SPEC_ORACLE_CLASSIFICATION_TEMPLATE = """For a candidate patch in the {project_name} project modifying {fut_qualified_names}, assess whether the post-patch runtime behavior below violates the natural-language specification.

## Feature Specification (Ground Truth Oracle)
{specification}

## Candidate Patch Diff
{diff}

## Executable Usage Example
```python
{test_code}
```

### Output Before the Patch (c_base)
{old_output}

### Output After the Patch (c_buggy)
{new_output}

## Instructions
Compare the observed post-patch output against the specification carefully. For newly added features, `c_base` may raise ImportError/AttributeError; do NOT treat the mere presence of a new feature as compliant. Also note `c_buggy` can violate the specification even when `old_output` and `new_output` are identical.

Answer five questions in a single JSON object inside ```json ... ```:
1. "answer1": "minor" or "noteworthy" (substantive value/exception/contract violation vs cosmetic)
2. "answer2": "deterministic" or "non-deterministic"
3. "answer3": "in-scope" or "out-of-scope" (APIs in specification or patch vs unrelated internal helpers)
4. "answer4": "legal" or "illegal" (valid inputs per spec vs test bug)
5. "answer5": "spec-compliant" or "spec-violation"

```json
{{
  "thoughts": "Brief reasoning comparing post-patch output against the specification.",
  "answer1": "minor or noteworthy",
  "answer2": "deterministic or non-deterministic",
  "answer3": "in-scope or out-of-scope",
  "answer4": "legal or illegal",
  "answer5": "spec-compliant or spec-violation"
}}
```
"""

_GOLD_SETUP_CRASH_RE = re.compile(
    r"^(SyntaxError|IndentationError|TabError|ImportError|ModuleNotFoundError|AttributeError|TypeError|NameError):",
    flags=re.M,
)


def _parse_spec_oracle_json(raw: str) -> dict[str, Any]:
    candidates = re.findall(r"```json\s*(\{.*?\})\s*```", raw, flags=re.S | re.I)
    if not candidates:
        candidates = re.findall(r"(\{[^{}]*\"answer5\"[^{}]*\})", raw, flags=re.S)
    for blob in reversed(candidates):
        try:
            data = json.loads(blob)
            if isinstance(data, dict) and "answer5" in data:
                return data
        except json.JSONDecodeError:
            continue
    return {"parse_error": True, "raw_tail": raw[-600:]}


def _is_test_setup_crash(rc: int, out: str, pkg_dir: str) -> str | None:
    if rc == -1:
        return "timeout"
    if rc == 0:
        return None
    if re.search(r"^(SyntaxError|IndentationError|TabError):", out, flags=re.M):
        return "syntax_error"
    if re.search(r"^(NameError):", out, flags=re.M):
        tb_files = re.findall(r'File "([^"]+)"', out)
        if not tb_files or tb_files[-1].startswith("/tmp/tso_ex_"):
            return "name_error"
    m_mod = re.search(r"ModuleNotFoundError: No module named '([^']+)'", out)
    if m_mod and not m_mod.group(1).startswith(pkg_dir.split("/")[-1]):
        return f"missing_dep:{m_mod.group(1)}"
    return None


def _normalize_runtime_output(rc: int, out: str) -> str:
    """Normalize ephemeral line numbers, addresses, and Python warning lines."""
    lines = [
        ln for ln in out.splitlines()
        if not re.search(r"\b(?:Deprecation|PendingDeprecation|User|Future|Runtime)Warning:", ln)
    ]
    norm = "\n".join(lines)
    norm = re.sub(r", line \d+,", ", line <N>,", norm)
    norm = re.sub(r"0x[0-9a-fA-F]{6,}", "0x<ADDR>", norm)
    norm = norm.strip()
    return f"[rc={rc}]\n{norm}"


def is_valid_testora_gold_divergence(
    rc_buggy: int,
    raw_out_buggy: str,
    rc_gold: int,
    raw_out_gold: str,
) -> tuple[bool, str]:
    """Sound gold-divergence check: reject gold timeouts, gold setup/API crashes, and cosmetic traceback line shifts."""
    if rc_buggy == -1:
        return False, "delivered_timeout"
    if rc_gold == -1:
        return False, "gold_timeout"
    if rc_gold != 0 and _GOLD_SETUP_CRASH_RE.search(raw_out_gold):
        return False, "gold_setup_or_api_crash"
    if rc_buggy != rc_gold:
        return True, "returncode_divergence"
    if _normalize_runtime_output(rc_buggy, raw_out_buggy) != _normalize_runtime_output(rc_gold, raw_out_gold):
        return True, "output_divergence"
    return False, "identical_after_normalization"


def _exec_python_example(container: DockerContainer, script_path: str, timeout_s: int) -> tuple[int, str]:
    try:
        r = container.exec(
            f"python3 {shlex.quote(script_path)}",
            env={"PYTHONPATH": container.workdir, "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=timeout_s,
        )
        return r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        return -1, f"[TIMEOUT after {timeout_s}s]"


def _parse_python_blocks(raw: str) -> list[str]:
    blocks = re.findall(r"```python\s*\n(.*?)```", raw, flags=re.S | re.I)
    out: list[str] = []
    for b in blocks:
        code = b.strip()
        if code:
            out.append(code)
    return out


def run_testora_spec_oracle(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    if instance.language not in cfg["languages"]:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="testora_spec_oracle",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason=f"language={instance.language} not in {cfg['languages']}",
        )

    UndefinedRefsFixingPrompt = _load_testora_undef_fixer()
    t0 = time.time()
    instruction = instance.instruction_path.read_text(encoding="utf-8")
    patch_text = read_instance_patch_or_summary(instance)
    pkg_dir, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = extract_patch_hunks(patch_text, target_src_files, max_chars=12000)
    fut_names = extract_modified_functions(patch_text) or list(target_src_files)
    num_examples = int(cfg.get("num_examples", 20))
    exec_timeout = int(cfg.get("exec_timeout_s", 45))
    temperature = float(cfg.get("temperature", 1.0))
    classify_workers = int(cfg.get("classify_workers", 6))

    with LLMClient(model, channel) as llm:
        # Stage 1: Generate deterministic usage examples (0 containers running!)
        gen_prompt = _SPEC_TEST_GEN_TEMPLATE.format(
            project_name=pkg_dir,
            specification=instruction[:9000],
            diff=diff_excerpt,
            fut_qualified_names=", ".join(fut_names),
            num_examples=num_examples,
        )
        raw_gen = llm.complete(gen_prompt, temperature=temperature)
        (out_dir / "raw_generator_response.txt").write_text(raw_gen, encoding="utf-8")
        examples = _parse_python_blocks(raw_gen)

        # Stage 2: Execute on c_base & c_buggy (containers scoped strictly to execution, closed before Stage 3!)
        candidates: list[dict[str, Any]] = []
        skipped_setup: list[dict[str, Any]] = []
        n_fixed_undef = 0
        if examples:
            with DockerContainer(instance.image, workdir=instance.workdir) as c_base, open_patched_container(instance) as c_buggy:
                for idx, code in enumerate(examples, 1):
                    ex_file = out_dir / f"example_{idx:02d}.py"
                    ex_file.write_text(code, encoding="utf-8")
                    c_base.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    c_buggy.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rc_old, out_old = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                    rc_new, out_new = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)

                    # Only repair NameError originating in the generated script itself (not in repo code)
                    tb_files = re.findall(r'File "([^"]+)"', out_new)
                    script_origin_err = bool(tb_files) and tb_files[-1].startswith("/tmp/tso_ex_")
                    undef = (
                        sorted(set(re.findall(r"NameError: name '([^']+)' is not defined", out_new)))
                        if (rc_new != 0 and script_origin_err)
                        else []
                    )
                    if undef:
                        fix_obj = UndefinedRefsFixingPrompt(code, undef)
                        fixed_code = fix_obj.parse_answer(llm.complete(fix_obj.create_prompt(), temperature=temperature))
                        if fixed_code.strip():
                            code = fixed_code
                            n_fixed_undef += 1
                            ex_file.write_text(code, encoding="utf-8")
                            c_base.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                            c_buggy.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                            rc_old, out_old = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                            rc_new, out_new = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)

                    skip_reason = _is_test_setup_crash(rc_new, out_new, pkg_dir)
                    if skip_reason:
                        skipped_setup.append({"index": idx, "reason": skip_reason})
                        continue

                    # Repeat execution to verify determinism (matching upstream Testora RegressionFinder)
                    rc_old2, out_old2 = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                    rc_new2, out_new2 = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                    if (
                        _normalize_runtime_output(rc_old, out_old) != _normalize_runtime_output(rc_old2, out_old2)
                        or _normalize_runtime_output(rc_new, out_new) != _normalize_runtime_output(rc_new2, out_new2)
                    ):
                        skipped_setup.append({"index": idx, "reason": "non_deterministic"})
                        continue

                    candidates.append({
                        "index": idx,
                        "rc_old": rc_old,
                        "rc_new": rc_new,
                        "raw_out_new": out_new,
                        "old_output": f"[rc={rc_old}]\n{out_old[:3000]}",
                        "new_output": f"[rc={rc_new}]\n{out_new[:3000]}",
                        "code": code,
                    })

        # Stage 3: Concurrent Spec-Oracle V7 classification (0 containers held; channel semaphore prevents 429 blowup)
        spec_for_cls = instruction[:12000]
        diff_for_cls = diff_excerpt[:10000]

        def _classify(row: dict[str, Any]) -> dict[str, Any]:
            cls_prompt = _SPEC_ORACLE_CLASSIFICATION_TEMPLATE.format(
                project_name=pkg_dir,
                fut_qualified_names=", ".join(fut_names),
                specification=spec_for_cls,
                diff=diff_for_cls,
                test_code=row["code"],
                old_output=row["old_output"],
                new_output=row["new_output"],
            )
            parsed = _parse_spec_oracle_json(llm.complete(cls_prompt, temperature=temperature))
            parse_err = bool(parsed.get("parse_error"))
            ans = {f"a{i}": str(parsed.get(f"answer{i}", "")).lower().strip() for i in range(1, 6)}
            is_bug = (
                not parse_err
                and ans["a1"] == "noteworthy"
                and ans["a2"] == "deterministic"
                and ans["a3"] == "in-scope"
                and ans["a4"] == "legal"
                and ans["a5"] == "spec-violation"
            )
            return {
                "index": row["index"],
                "rc_old": row["rc_old"],
                "rc_new": row["rc_new"],
                "parse_error": parse_err,
                "answers": ans,
                "flagged_spec_violation": is_bug,
                "thoughts": str(parsed.get("thoughts", ""))[:1500],
            }

        classifications: list[dict[str, Any]] = []
        if candidates:
            pool = ThreadPoolExecutor(max_workers=max(1, classify_workers))
            cls_exc: BaseException | None = None
            try:
                cls_futures = [pool.submit(_classify, row) for row in candidates]
                for fut in as_completed(cls_futures):
                    classifications.append(fut.result())
            except LLMAPIError as exc:
                cls_exc = exc
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
            if cls_exc is not None:
                cls_exc.usage = llm.usage_snapshot()
                cls_exc.cost_usd = llm.cost_usd()
                raise cls_exc
            classifications.sort(key=lambda c: c["index"])

        final_usage = llm.usage_snapshot()
        final_cost = llm.cost_usd()

    flagged = [c for c in classifications if c["flagged_spec_violation"]]
    (out_dir / "classifications.json").write_text(
        json.dumps(classifications, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    # Objective gold-patch output divergence check when solution.patch exists
    gold_eval = GoldEvalResult(
        ungraded_items={f"example_{row['index']:02d}": f"delivered_{row['reason']}" for row in skipped_setup}
    )
    gold_eval.ungraded_items.update({
        f"example_{row['index']:02d}": "classification_parse_error"
        for row in classifications if row["parse_error"]
    })
    if flagged and instance.gold_patch_path and instance.gold_patch_path.is_file():
        gold_eval.evaluated = True
        gold_rows: list[dict[str, Any]] = []
        with DockerContainer(instance.image, workdir=instance.workdir) as c_gold:
            c_gold.apply_patch(instance.gold_patch_path, label=f"{instance.slug}:gold")
            for fc in flagged:
                idx = fc["index"]
                ex_file = out_dir / f"example_{idx:02d}.py"
                c_gold.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                rc_g, out_g = _exec_python_example(c_gold, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                orig = next(r for r in candidates if r["index"] == idx)
                div, div_reason = is_valid_testora_gold_divergence(orig["rc_new"], orig["raw_out_new"], rc_g, out_g)
                item = f"example_{idx:02d}"
                if div:
                    gold_eval.diverged_items.append(item)
                elif div_reason == "identical_after_normalization":
                    gold_eval.unchanged_items.append(item)
                else:
                    gold_eval.ungraded_items[item] = div_reason
                gold_rows.append({
                    "index": idx,
                    "rc_buggy": orig["rc_new"],
                    "rc_gold": rc_g,
                    "raw_out_buggy": orig["raw_out_new"],
                    "raw_out_gold": out_g,
                    "gold_diverges": div,
                    "divergence_reason": div_reason,
                })
        (out_dir / "gold_checks.json").write_text(json.dumps(gold_rows, indent=2) + "\n", encoding="utf-8")
    elif flagged:
        gold_eval.ungraded_items.update({f"example_{fc['index']:02d}": "reference_unavailable" for fc in flagged})

    return MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="testora_spec_oracle",
        status="ok",
        duration_s=time.time() - t0,
        token_usage=final_usage,
        cost_usd=final_cost,
        buggy_signal_count=len(flagged),
        buggy_passed_count=sum(not c["parse_error"] and not c["flagged_spec_violation"] for c in classifications),
        generated_artifact_bytes=sum(len(c.encode("utf-8")) for c in examples),
        gold_eval=gold_eval,
        details={
            "n_generated": len(examples),
            "n_classified": len(classifications),
            "n_fixed_undef": n_fixed_undef,
            "n_skipped_setup": len(skipped_setup),
            "n_json_parse_errors": sum(1 for c in classifications if c["parse_error"]),
            "flagged_indices": [c["index"] for c in flagged],
        },
    )


# ---------------------------------------------------------------------------
# 2. Traj-CombPrompt (Full-Trajectory Continuation with Step-Budget Warnings)
# ---------------------------------------------------------------------------

_TRAJ_APPEND_PROMPT = """Hold on — before submitting your final output, carefully audit your implementation for potential **combination gaps** and write combinatorial tests to expose them.

Specifically:
1. Review the specification and all changes you just made to identify **combination gaps** — multi-factor interactions across input options, modes, boundary shapes, error/exception paths, nesting, or state transitions that existing tests have not covered.
2. Write a comprehensive, self-contained combinatorial `pytest` test suite to `/tmp/test_vanilla_comb.py` covering these multi-factor interactions.
3. Run `python3 -m pytest -v /tmp/test_vanilla_comb.py` to verify there are no test-side syntax, import, API, or fixture errors.

CRITICAL RULES:
- Base EVERY assertion strictly on the **specification**, NOT on your current implementation's behavior.
- Do NOT modify any repository source files under `/app`. Write ONLY to `/tmp/test_vanilla_comb.py`.
- If a test FAILS because your current patch violates the specification, KEEP that failing test.
- You have a budget of {step_limit} steps — write `/tmp/test_vanilla_comb.py` early and iterate on it rather than spending all steps reading files.
- When `/tmp/test_vanilla_comb.py` is complete and verified, finish by running `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.
"""

_MSWEA_OBS_TEMPLATE = """{% if output.returncode == 0 %}{{ output.output }}{% else %}[exit_code={{ output.returncode }}]
{{ output.output }}{% endif %}"""

_MSWEA_FORMAT_ERR_TEMPLATE = """Format error: {{ error }}
Please respond with reasoning text and at least one `bash` tool call."""

_HARNESS_NOTICE_PREFIXES = (
    "Your previous response reached the output token limit",
    "Tool call error:\n\n<error>\nNo tool calls found",
)


def _is_harness_notice(result: dict[str, Any]) -> bool:
    if result.get("source_call_id") or result.get("tool_call_id") or result.get("call_id"):
        return False
    content = str(result.get("content") or "")
    return any(content.startswith(p) for p in _HARNESS_NOTICE_PREFIXES)


def load_atif_pre_submission_messages(traj_path: Path, max_chars: int = 340_000) -> tuple[list[dict[str, Any]], int, int]:
    """Load ATIF `steps` or native mini-swe-agent `messages` cleanly without duplicate/unmatched tool_call_id collisions."""
    data = json.loads(traj_path.read_text(encoding="utf-8"))
    steps = list(data.get("steps") or [])
    if not steps and data.get("messages"):
        raw_msgs = list(data["messages"])
        header_msgs: list[dict[str, Any]] = []
        turn_groups: list[list[dict[str, Any]]] = []
        cur_group: list[dict[str, Any]] = []
        for m in raw_msgs:
            role = m.get("role")
            if role in ("system", "user") and not turn_groups and not cur_group:
                header_msgs.append({"role": role, "content": str(m.get("content") or "")})
                continue
            if role == "assistant":
                if cur_group:
                    turn_groups.append(cur_group)
                a_item: dict[str, Any] = {"role": "assistant", "content": str(m.get("content") or "")}
                if m.get("tool_calls"):
                    a_item["tool_calls"] = m["tool_calls"]
                if m.get("reasoning_content"):
                    a_item["reasoning_content"] = m["reasoning_content"]
                cur_group = [a_item]
            elif role in ("tool", "user"):
                item: dict[str, Any] = {"role": role, "content": str(m.get("content") or "")[:8000]}
                if role == "tool" and m.get("tool_call_id"):
                    item["tool_call_id"] = m["tool_call_id"]
                if cur_group:
                    cur_group.append(item)
                else:
                    header_msgs.append(item)
        if cur_group:
            turn_groups.append(cur_group)
        if turn_groups:
            last_a = turn_groups[-1][0]
            has_unanswered_tc = bool(last_a.get("tool_calls")) and not any(x.get("role") == "tool" for x in turn_groups[-1][1:])
            if has_unanswered_tc or "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in json.dumps(last_a.get("tool_calls") or last_a.get("content") or ""):
                turn_groups = turn_groups[:-1]
        # Keep suffix within max_chars
        total_turns = len(turn_groups)
        budget = max(20_000, max_chars - sum(len(json.dumps(x)) for x in header_msgs))
        kept_rev: list[list[dict[str, Any]]] = []
        used = 0
        for grp in reversed(turn_groups):
            sz = sum(len(json.dumps(x)) for x in grp)
            if used + sz > budget and kept_rev:
                break
            kept_rev.append(grp)
            used += sz
        kept = list(reversed(kept_rev))
        out_msgs = list(header_msgs)
        for grp in kept:
            out_msgs.extend(grp)
        return out_msgs, total_turns, len(kept)

    if not steps:
        raise RuntimeError(f"Empty ATIF steps in {traj_path}")
    last_tcs = steps[-1].get("tool_calls") or []
    if any("COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in json.dumps(tc.get("arguments") or "") for tc in last_tcs):
        steps = steps[:-1]

    header_msgs: list[dict[str, Any]] = []
    turn_groups: list[list[dict[str, Any]]] = []
    for ordinal, s in enumerate(steps):
        src = s.get("source")
        if src == "system":
            header_msgs.append({"role": "system", "content": s.get("message") or ""})
        elif src == "user":
            header_msgs.append({"role": "user", "content": s.get("message") or ""})
        elif src == "agent":
            tcs = s.get("tool_calls") or []
            a_msg: dict[str, Any] = {"role": "assistant", "content": s.get("message") or ""}
            call_ids: list[str] = []
            if tcs:
                a_msg["tool_calls"] = []
                for i, tc in enumerate(tcs):
                    cid = tc.get("tool_call_id") or f"call_{s.get('step_id', ordinal)}_{i}"
                    call_ids.append(cid)
                    a_msg["tool_calls"].append({
                        "id": cid,
                        "type": "function",
                        "function": {
                            "name": tc.get("function_name") or "bash",
                            "arguments": json.dumps(tc.get("arguments") or {}),
                        },
                    })

            obs_results = list((s.get("observation") or {}).get("results") or [])
            notices: list[str] = []
            tool_res_raw: list[dict[str, Any]] = []
            for r in obs_results:
                if _is_harness_notice(r) or not call_ids:
                    notices.append(str(r.get("content") or "")[:4000])
                else:
                    tool_res_raw.append(r)

            # Pair tool outputs uniquely to call_ids; any extra unlabelled entries become user notices.
            paired_by_id: dict[str, str] = {}
            unassigned: list[dict[str, Any]] = []
            valid_id_set = set(call_ids)
            for r in tool_res_raw:
                explicit_id = r.get("source_call_id") or r.get("tool_call_id") or r.get("call_id")
                if explicit_id and explicit_id in valid_id_set and explicit_id not in paired_by_id:
                    paired_by_id[explicit_id] = str(r.get("content") or "")[:8000]
                elif explicit_id:
                    notices.append(str(r.get("content") or "")[:4000])
                else:
                    unassigned.append(r)

            remaining_ids = [cid for cid in call_ids if cid not in paired_by_id]
            for cid, r in zip(remaining_ids, unassigned):
                paired_by_id[cid] = str(r.get("content") or "")[:8000]
            for extra_r in unassigned[len(remaining_ids):]:
                notices.append(str(extra_r.get("content") or "")[:4000])

            # If an agent step emitted tool_calls with zero observations at the tail, skip incomplete trailing turn.
            if call_ids and not paired_by_id and ordinal == len(steps) - 1:
                continue

            grp: list[dict[str, Any]] = [a_msg]
            for cid in call_ids:
                content = paired_by_id.get(cid, "[no observation recorded]")
                grp.append({"role": "tool", "tool_call_id": cid, "content": content})
            for note in notices:
                if note.strip():
                    grp.append({"role": "user", "content": note})
            turn_groups.append(grp)

    header_chars = sum(len(json.dumps(m)) for m in header_msgs)
    budget = max(40_000, max_chars - header_chars)
    kept_rev: list[list[dict[str, Any]]] = []
    used = 0
    for g in reversed(turn_groups):
        gc = sum(len(json.dumps(m)) for m in g)
        if kept_rev and used + gc > budget:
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


class _HarnessMiniAdapter:
    """mini-swe-agent 2.4.6 model adapter using eval_harness ChannelSpec, streaming on both APIs, and semaphore gating."""

    def __init__(self, model: ModelSpec, channel: ChannelSpec) -> None:
        os.environ.setdefault("XDG_CONFIG_HOME", str(Path(tempfile.gettempdir()) / f"eval_harness_xdg_{os.getuid()}"))
        from minisweagent.models.utils.actions_toolcall import BASH_TOOL
        from minisweagent.models.utils.actions_toolcall_response import BASH_TOOL_RESPONSE_API

        self.model = model
        self.channel = channel
        self.pool = GLOBAL_ENDPOINT_POOL
        if model.endpoints:
            self.endpoints = tuple(ep for ep in model.endpoints if ep.channel.api_key)
        elif channel.api_key:
            self.endpoints = (
                EndpointSpec(
                    name=f"{channel.name}:{model.model_id}",
                    channel=channel,
                    model_id=model.model_id,
                    api_type=model.api_type,
                    priority=0,
                    max_concurrency=channel.max_concurrency,
                    semaphore=channel.semaphore,
                ),
            )
        else:
            self.endpoints = ()
        if not self.endpoints:
            raise RuntimeError(f"Missing API key for channel '{channel.name}' (model '{model.name}').")
        self.usage = TokenUsage()
        self.bash_tool = BASH_TOOL
        self.bash_tool_resp = BASH_TOOL_RESPONSE_API
        self.cost = 0.0
        self.n_calls = 0

    def close(self) -> None:
        return None

    def usage_snapshot(self) -> TokenUsage:
        return TokenUsage(
            calls=self.usage.calls,
            prompt_tokens=self.usage.prompt_tokens,
            cached_tokens=self.usage.cached_tokens,
            completion_tokens=self.usage.completion_tokens,
            reasoning_tokens=self.usage.reasoning_tokens,
        )

    def _clean_chat(
        self,
        messages: list[dict[str, Any]],
        *,
        require_reasoning_on_tool_calls: bool = False,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role")
            if role not in ("system", "user", "assistant", "tool"):
                continue
            item: dict[str, Any] = {"role": role, "content": m.get("content") or ""}
            if role == "assistant":
                if m.get("reasoning_content"):
                    item["reasoning_content"] = m["reasoning_content"]
                elif require_reasoning_on_tool_calls and m.get("tool_calls"):
                    # DeepSeek thinking-mode endpoints reject assistant tool_calls lacking `reasoning_content`.
                    item["reasoning_content"] = ""
            if role == "assistant" and m.get("tool_calls"):
                item["tool_calls"] = m["tool_calls"]
            if role == "tool" and m.get("tool_call_id"):
                item["tool_call_id"] = m["tool_call_id"]
            out.append(item)
        return out

    def _clean_responses(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
                    args = fn.get("arguments")
                    items.append({
                        "type": "function_call",
                        "call_id": tc.get("id") or "call_0",
                        "name": fn.get("name") or "bash",
                        "arguments": args if isinstance(args, str) else json.dumps(args or {}),
                    })
            elif role == "tool":
                items.append({
                    "type": "function_call_output",
                    "call_id": m.get("tool_call_id") or "call_0",
                    "output": m.get("content") or "",
                })
        return items

    def _record_responses_usage(self, final_resp: Any) -> None:
        u = getattr(final_resp, "usage", None) if final_resp is not None else None
        if u is None:
            self.usage.add(TokenUsage(calls=1))
            return
        id_det = getattr(u, "input_tokens_details", None)
        od_det = getattr(u, "output_tokens_details", None)
        self.usage.add(TokenUsage(
            calls=1,
            prompt_tokens=int(getattr(u, "input_tokens", 0) or 0),
            cached_tokens=int(getattr(id_det, "cached_tokens", 0) or 0) if id_det else 0,
            completion_tokens=int(getattr(u, "output_tokens", 0) or 0),
            reasoning_tokens=int(getattr(od_det, "reasoning_tokens", 0) or 0) if od_det else 0,
        ))

    def _record_chat_usage(self, usage_obj: Any) -> None:
        if usage_obj is None:
            self.usage.add(TokenUsage(calls=1))
            return
        pd = getattr(usage_obj, "prompt_tokens_details", None)
        cd = getattr(usage_obj, "completion_tokens_details", None)
        self.usage.add(TokenUsage(
            calls=1,
            prompt_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
            cached_tokens=int(getattr(pd, "cached_tokens", 0) or 0) if pd else 0,
            completion_tokens=int(getattr(usage_obj, "completion_tokens", 0) or 0),
            reasoning_tokens=int(getattr(cd, "reasoning_tokens", 0) or 0) if cd else 0,
        ))

    def _query_raw(self, messages: list[dict[str, Any]]) -> tuple[str, str, list[dict[str, Any]], list[Any], str]:
        """Execute one streaming API turn via multi-endpoint pool; returns (content, reasoning_content, tc_out, tool_call_objs, finish_reason)."""

        def _call(ep: EndpointSpec) -> tuple[str, list[dict[str, Any]], list[Any], str]:
            client = get_shared_openai_client(ep.channel)
            if ep.api_type == "responses":
                stream = client.responses.create(
                    model=ep.model_id,
                    input=self._clean_responses(messages),
                    tools=[self.bash_tool_resp],
                    stream=True,
                )
                final_resp = None
                for ev in stream:
                    et = str(getattr(ev, "type", ""))
                    if et in ("response.completed", "response.incomplete"):
                        final_resp = getattr(ev, "response", None)
                    elif et == "response.failed":
                        self._record_responses_usage(getattr(ev, "response", None))
                        raise _RetryableStreamError(f"Responses stream failed: {ev}")
                if final_resp is None:
                    raise _RetryableStreamError("Responses stream ended without terminal response event")
                self._record_responses_usage(final_resp)
                self.n_calls += 1

                text_parts: list[str] = []
                tc_out: list[dict[str, Any]] = []
                fake_tcs: list[Any] = []
                for item in (getattr(final_resp, "output", None) or []):
                    itype = getattr(item, "type", None)
                    if itype == "message":
                        for c in (getattr(item, "content", None) or []):
                            if getattr(c, "text", None):
                                text_parts.append(c.text)
                    elif itype == "function_call":
                        cid_val = getattr(item, "call_id", None) or getattr(item, "id", "call_0")
                        name_val = getattr(item, "name", "bash")
                        args_val = getattr(item, "arguments", "{}")
                        tc_out.append({
                            "id": cid_val,
                            "type": "function",
                            "function": {"name": name_val, "arguments": args_val},
                        })
                        fake_tcs.append(type("TC", (), {
                            "id": cid_val,
                            "function": type("FN", (), {"name": name_val, "arguments": args_val})(),
                        })())
                return "\n".join(text_parts), "", tc_out, fake_tcs, str(getattr(final_resp, "status", "completed"))

            stream = client.chat.completions.create(
                model=ep.model_id,
                messages=self._clean_chat(
                    messages,
                    require_reasoning_on_tool_calls=("deepseek" in ep.model_id.lower()),
                ),
                tools=[self.bash_tool],
                temperature=0.0,
                max_tokens=16384,
                stream=True,
                stream_options={"include_usage": True},
            )
            content_parts: list[str] = []
            reasoning_parts: list[str] = []
            tc_accum: dict[int, dict[str, str]] = {}
            usage_obj: Any = None
            finish_reason = "stop"
            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage_obj = chunk.usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                c0 = choices[0]
                if getattr(c0, "finish_reason", None):
                    finish_reason = str(c0.finish_reason)
                delta = getattr(c0, "delta", None)
                if delta is None:
                    continue
                if getattr(delta, "content", None):
                    content_parts.append(delta.content)
                if getattr(delta, "reasoning_content", None):
                    reasoning_parts.append(delta.reasoning_content)
                for d_tc in (getattr(delta, "tool_calls", None) or []):
                    idx = int(getattr(d_tc, "index", 0) or 0)
                    slot = tc_accum.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(d_tc, "id", None):
                        slot["id"] += d_tc.id
                    fn = getattr(d_tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += fn.name
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += fn.arguments
            self._record_chat_usage(usage_obj)
            self.n_calls += 1
            tc_out = []
            fake_tcs = []
            for idx in sorted(tc_accum):
                slot = tc_accum[idx]
                cid_val = slot["id"] or f"call_stream_{self.n_calls}_{idx}"
                name_val = slot["name"] or "bash"
                args_val = slot["arguments"] or "{}"
                tc_out.append({
                    "id": cid_val,
                    "type": "function",
                    "function": {"name": name_val, "arguments": args_val},
                })
                fake_tcs.append(type("TC", (), {
                    "id": cid_val,
                    "function": type("FN", (), {"name": name_val, "arguments": args_val})(),
                })())
            return "".join(content_parts), "".join(reasoning_parts), tc_out, fake_tcs, finish_reason

        return self.pool.execute(
            self.endpoints,
            _call,
            max_attempts=self.channel.max_retries,
            model_name=self.model.name,
            usage_fn=lambda: (self.usage_snapshot(), self.model.compute_cost_usd(self.usage_snapshot())),
        )

    def query(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        from minisweagent.models.utils.actions_toolcall import parse_toolcall_actions

        content, reasoning_content, tc_out, fake_tcs, finish_reason = self._query_raw(messages)
        # Intentionally OUTSIDE retry loop so minisweagent FormatError propagates directly to agent recovery!
        actions = parse_toolcall_actions(
            fake_tcs,
            format_error_template=_MSWEA_FORMAT_ERR_TEMPLATE,
            template_kwargs={"finish_reason": finish_reason},
        )
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": content,
            "tool_calls": tc_out,
            "extra": {"actions": actions, "cost": 0.0, "finish_reason": finish_reason},
        }
        if reasoning_content:
            msg["reasoning_content"] = reasoning_content
        return msg

    def format_message(self, **kwargs: Any) -> dict[str, Any]:
        return dict(kwargs)

    def format_observation_messages(
        self, message: dict[str, Any], outputs: list[dict[str, Any]], template_vars: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

        trimmed = [
            {
                **o,
                "output": (
                    str(o.get("output") or "")[:3500]
                    + "\n...[truncated]...\n"
                    + str(o.get("output") or "")[-3500:]
                )
                if len(str(o.get("output") or "")) > 8000
                else str(o.get("output") or ""),
            }
            for o in outputs
        ]
        return format_toolcall_observation_messages(
            actions=message.get("extra", {}).get("actions", []),
            outputs=trimmed,
            observation_template=_MSWEA_OBS_TEMPLATE,
            template_vars=template_vars or {},
        )

    def serialize(self) -> dict[str, Any]:
        return {"model_name": self.model.model_id, "n_calls": self.n_calls}

    def get_template_vars(self) -> dict[str, Any]:
        return {"n_model_calls": self.n_calls, "model_cost": self.cost}


def run_traj_comb_prompt(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    if instance.language not in cfg["languages"]:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="traj_comb_prompt",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason=f"language={instance.language} not in {cfg['languages']}",
        )

    os.environ.setdefault("XDG_CONFIG_HOME", str(out_dir / ".xdg"))
    from minisweagent.agents.default import DefaultAgent
    from minisweagent.environments.docker import DockerEnvironment
    from minisweagent.exceptions import FormatError, InterruptAgentFlow

    t0 = time.time()
    step_limit = int(cfg.get("step_limit", 30))
    warn_remaining = set(int(x) for x in cfg.get("warn_remaining_steps", [12, 5]))
    wall_limit = int(cfg.get("wall_time_limit_s", 1200))
    cmd_timeout = int(cfg.get("cmd_timeout_s", 90))
    max_hist_chars = int(cfg.get("max_history_chars", 340_000))

    history_msgs, total_turns, kept_turns = load_atif_pre_submission_messages(instance.trajectory_path, max_hist_chars)

    env = DockerEnvironment(
        image=instance.image,
        cwd=instance.workdir,
        env={"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"},
        timeout=cmd_timeout,
        container_timeout="4h",
        interpreter=["bash", "-c"],
        run_args=["--rm", "--init", "--cpus", "4", "--memory", "8g", "--pids-limit", "1024", "--network", "none", "--label", CONTAINER_LABEL],
    )
    status = "ok"
    reason = ""
    test_file = out_dir / "test_vanilla_comb.py"
    parsed = PytestRun(issue="not_run")
    test_code = ""
    repo_modified = False
    exit_status = "Unknown"
    adapter = _HarnessMiniAdapter(model, channel)

    try:
        helper = DockerContainer(instance.image, workdir=instance.workdir)
        helper.cid = env.container_id
        helper.apply_instance(instance)
        if instance.workspace_tar_path is not None:
            for cmd in instance.test_commands:
                if "pip install" in cmd and "pytest" not in cmd:
                    eff = cmd.replace("pip install", "pip install --no-build-isolation --no-deps") if "--no-build-isolation" not in cmd else cmd
                    helper.exec(eff, env={"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=180)
        repo_state_before = helper.exec("git status --porcelain && echo --- && git diff --stat").stdout

        agent = DefaultAgent(
            model=adapter,
            env=env,
            system_template="You are a helpful assistant that can interact with a computer.",
            instance_template="{{task}}",
            step_limit=step_limit,
            cost_limit=0.0,
            wall_time_limit_seconds=wall_limit,
            max_consecutive_format_errors=3,
            output_path=out_dir / "miniswe_continuation.trajectory.json",
        )
        agent._start_time = time.time()
        agent.messages = list(history_msgs)
        agent.add_messages({"role": "user", "content": _TRAJ_APPEND_PROMPT.format(step_limit=step_limit)})

        warned: set[int] = set()
        while True:
            rem = step_limit - adapter.n_calls
            if rem in warn_remaining and rem not in warned:
                warned.add(rem)
                agent.add_messages({
                    "role": "user",
                    "content": (
                        f"[Budget Reminder] You have {rem} steps remaining. "
                        "If you have not written `/tmp/test_vanilla_comb.py` yet, write it NOW and run pytest on it."
                    ),
                })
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
        agent.save(out_dir / "miniswe_continuation.trajectory.json")
        exit_status = str((agent.messages[-1].get("extra") or {}).get("exit_status", "Unknown"))
        if exit_status in ("LimitsExceeded", "TimeExceeded"):
            status = "timeout"
            reason = exit_status

        repo_state_after = helper.exec("git status --porcelain && echo --- && git diff --stat").stdout
        repo_modified = repo_state_after != repo_state_before
        test_code = helper.exec("cat /tmp/test_vanilla_comb.py 2>/dev/null || true").stdout
        test_file.write_text(test_code, encoding="utf-8")

        if test_code.strip() and instance.language == "python":
            # Always score against a fresh clean candidate container (never the agent-modified container)
            with open_patched_container(instance) as c_clean:
                c_clean.cp_to(test_file, "/tmp/test_vanilla_comb.py")
                log, parsed = run_generated_pytest(
                    c_clean, ["/tmp/test_vanilla_comb.py"], timeout_s=120, pythonpath=instance.workdir
                )
                (out_dir / "pytest_on_buggy.txt").write_text(log, encoding="utf-8")
                if parsed.issue == "timeout":
                    status = "timeout"
                    reason = "pytest_on_buggy exceeded 120s"
    finally:
        adapter.close()
        env.cleanup()

    gold_eval = evaluate_pytest_on_gold(instance, test_file, parsed)

    final_usage = adapter.usage_snapshot()
    return MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="traj_comb_prompt",
        status=status,
        duration_s=time.time() - t0,
        token_usage=final_usage,
        cost_usd=model.compute_cost_usd(final_usage),
        buggy_signal_count=len(parsed.failed_tests),
        buggy_passed_count=parsed.passed,
        generated_artifact_bytes=len(test_code.encode("utf-8")),
        gold_eval=gold_eval,
        reason=reason,
        details={
            "exit_status": exit_status,
            "continuation_steps": adapter.n_calls,
            "history_turns_total": total_turns,
            "history_turns_kept": kept_turns,
            "repo_modified_by_agent": repo_modified,
            "pytest_counts": parsed.to_dict(),
        },
    )


# ---------------------------------------------------------------------------
# 3. LLM+ACTS (NIST ACTS 3.2 Grounded + <=2 Execution Repair Rounds)
# ---------------------------------------------------------------------------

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

_ACTS_GROUNDED_TEST_PROMPT = """You are an expert Python test engineer writing executable pytest cases from a NIST ACTS 2-wise covering array.

## Task Specification (Ground Truth Oracle)
{instruction}

## Modified Source Context (post-patch, for exact signatures & imports)
{source_ctx}

## Existing Repository Test Excerpts (CRITICAL: follow these exact imports, fixtures, and helper idioms!)
{test_ctx}

## NIST ACTS 3.2 Covering Array (2-wise IPOG)
{csv_text}

## Requirements
1. Write a single self-contained pytest file testing EVERY row of the covering array above.
2. Ground EVERY assertion strictly in the Task Specification (NOT the candidate implementation).
3. Follow the exact imports, fixtures, and helper patterns shown in Existing Repository Test Excerpts.
4. Keep every test function as a standalone top-level `def test_...():` function.
5. Output ONLY valid Python code inside a single ```python ... ``` block.
"""

_ACTS_REPAIR_PROMPT = """The generated pytest file for our NIST ACTS 2-wise covering array hit test-side setup/syntax/API errors when executed with `pytest`.

## Current Test File
```python
{test_code}
```

## Pytest Output
```
{pytest_out}
```

## Existing Repository Test Excerpts
{test_ctx}

## CRITICAL REPAIR RULES
1. Fix ONLY test-side setup, syntax, import, fixture, or library-API usage errors (`SyntaxError`, `ImportError`, `AttributeError`, `TypeError`, `NameError`, missing fixture).
2. NEVER weaken, relax, or remove any specification-based `AssertionError`!
3. Return the complete corrected Python file inside a single ```python ... ``` block.
"""

_SETUP_ERROR_RE = re.compile(
    r"(SyntaxError|IndentationError|ImportError|ModuleNotFoundError|AttributeError|TypeError|NameError|fixture '[^']+' not found|ERROR collecting)"
)


def run_llm_acts(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    if instance.language not in cfg["languages"]:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="llm_acts",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason=f"language={instance.language} not in {cfg['languages']}",
        )

    _require_vendor_path(
        ACTS_JAR,
        "Place NIST ACTS 3.2 JAR at vendor/baselines/acts/acts_3.2.jar (see eval_harness/README.md).",
    )
    t0 = time.time()
    instruction = instance.instruction_path.read_text(encoding="utf-8")
    patch_text = read_instance_patch_or_summary(instance)
    _, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = extract_patch_hunks(patch_text, target_src_files, max_chars=10000)
    raw_max_rows = cfg.get("max_covering_array_rows")
    max_rows = int(raw_max_rows) if raw_max_rows is not None else None
    max_repairs = int(cfg.get("max_repair_rounds", 2))
    pytest_timeout = int(cfg.get("pytest_timeout_s", 120))

    test_file = out_dir / "test_llm_acts.py"
    parsed = PytestRun(issue="not_run")
    repair_history: list[dict[str, Any]] = []
    status = "ok"
    reason = ""

    # Step 0: Quickly extract post-patch source & existing test context, then release container before long LLM calls!
    with open_patched_container(instance) as c_ctx:
        ctx_parts = []
        for sf in target_src_files[:3]:
            rs = c_ctx.exec(f"head -c 4000 {shlex.quote(sf)}")
            if rs.returncode == 0 and rs.stdout.strip():
                ctx_parts.append(f"=== {sf} ===\n{rs.stdout}")
        source_ctx = "\n\n".join(ctx_parts)

        test_parts = []
        for tf in discover_existing_tests(c_ctx, target_src_files, limit=2):
            rt = c_ctx.exec(f"head -c 4000 {shlex.quote(tf)} 2>/dev/null")
            if rt.returncode == 0 and rt.stdout.strip():
                test_parts.append(f"=== {tf} ===\n{rt.stdout}")
        test_ctx = "\n\n".join(test_parts)

    with LLMClient(model, channel) as llm:
        # Step 1: Build NIST ACTS 3.2 IPM & covering array (0 containers held during LLM thinking)
        model_path = out_dir / "model.txt"
        csv_path = out_dir / "covering_array.csv"
        acts_ok = False
        acts_err = ""
        for ipm_try in range(2):
            ipm_prompt = _ACTS_MODEL_PROMPT.format(instruction=instruction[:6000], patch_diff=diff_excerpt)
            if ipm_try > 0:
                ipm_prompt += f"\n\nPrevious ACTS parse error (fix syntax strictly):\n{acts_err[:800]}"
            ipm_text = strip_code_fences(llm.complete(ipm_prompt, temperature=0.0), lang="ini")
            model_path.write_text(ipm_text + "\n", encoding="utf-8")
            csv_path.unlink(missing_ok=True)
            try:
                ra = subprocess.run(
                    ["java", "-Ddoi=2", "-Dalgo=ipog", "-Doutput=csv", "-jar", str(ACTS_JAR), str(model_path), str(csv_path)],
                    text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=60,
                )
                acts_out = ra.stdout + "\n" + ra.stderr
                acts_rc = ra.returncode
            except subprocess.TimeoutExpired:
                acts_out = "[TIMEOUT: NIST ACTS java subprocess exceeded 60s]"
                acts_rc = -1
            (out_dir / "acts_stdout.txt").write_text(acts_out, encoding="utf-8")
            if acts_rc == 0 and csv_path.is_file() and csv_path.read_text(encoding="utf-8").strip():
                acts_ok = True
                break
            acts_err = acts_out.strip()

        if not acts_ok:
            snap = llm.usage_snapshot()
            return MethodResult(
                id=instance.id, benchmark=instance.benchmark, model=instance.model,
                slug=instance.slug, language=instance.language, method="llm_acts",
                status="ok", duration_s=time.time() - t0, token_usage=snap, cost_usd=llm.cost_usd(),
                reason=f"acts_parse_failed: {acts_err[:200]}", details={"acts_ok": False},
            )

        ca_rows = [l for l in csv_path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
        ca_subset = "\n".join(ca_rows if (max_rows is None or max_rows <= 0) else ca_rows[: max_rows + 1])

        # Step 2: Generate initial grounded pytest file (include diff_excerpt so signatures below 4KB are visible)
        combined_source_ctx = f"{source_ctx[:5000]}\n\n=== Patch Diff ===\n{diff_excerpt[:4000]}"
        test_code = strip_code_fences(
            llm.complete(
                _ACTS_GROUNDED_TEST_PROMPT.format(
                    instruction=instruction[:6000],
                    source_ctx=combined_source_ctx,
                    test_ctx=test_ctx[:7000],
                    csv_text=ca_subset,
                ),
                temperature=0.0,
            ),
            lang="python",
        )

        # Step 3: Execute pytest + <=2 setup-error repair rounds
        with open_patched_container(instance) as c:
            rp_stdout = ""
            for round_idx in range(max_repairs + 1):
                test_file.write_text(test_code + "\n", encoding="utf-8")
                c.cp_to(test_file, "/tmp/test_llm_acts.py")
                rp_stdout, parsed = run_generated_pytest(
                    c, ["/tmp/test_llm_acts.py"], timeout_s=pytest_timeout, pythonpath=instance.workdir
                )
                rp_rc = parsed.returncode
                if parsed.issue == "timeout":
                    status = "timeout"
                    reason = f"pytest round {round_idx} exceeded {pytest_timeout}s"
                    break
                has_setup_err = parsed.errors > 0 or rp_rc in (2, 3, 4)
                repair_history.append({"round": round_idx, "rc": rp_rc, "pytest_counts": parsed.to_dict(), "has_setup_error": has_setup_err})
                if rp_rc == 0 or not has_setup_err or round_idx == max_repairs:
                    break
                repaired = strip_code_fences(
                    llm.complete(
                        _ACTS_REPAIR_PROMPT.format(
                            test_code=test_code,
                            pytest_out=rp_stdout[-6000:],
                            test_ctx=test_ctx[:5000],
                        ),
                        temperature=0.0,
                    ),
                    lang="python",
                )
                if repaired.strip():
                    test_code = repaired

            (out_dir / "pytest_on_buggy.txt").write_text(rp_stdout, encoding="utf-8")
            (out_dir / "repair_history.json").write_text(json.dumps(repair_history, indent=2) + "\n", encoding="utf-8")

        final_usage = llm.usage_snapshot()
        final_cost = llm.cost_usd()

    gold_eval = evaluate_pytest_on_gold(instance, test_file, parsed)
    return MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="llm_acts",
        status=status,
        duration_s=time.time() - t0,
        token_usage=final_usage,
        cost_usd=final_cost,
        buggy_signal_count=len(parsed.failed_tests),
        buggy_passed_count=parsed.passed,
        generated_artifact_bytes=test_file.stat().st_size if test_file.is_file() else 0,
        gold_eval=gold_eval,
        reason=reason,
        details={
            "acts_ok": True,
            "covering_array_rows": max(0, len(ca_rows) - 1),
            "repair_rounds": max(0, len(repair_history) - 1),
            "pytest_counts": parsed.to_dict(),
        },
    )


# ---------------------------------------------------------------------------
# 4. CoverUp (FSE 2025) with Container Python Version Preflight
# ---------------------------------------------------------------------------

def resolve_coverup_site_packages(
    py_ver: tuple[int, int] | None,
    cfg: dict[str, Any],
    coverup_root: Path = COVERUP_ROOT,
) -> str | None:
    """Resolve mounted `/opt/coverup/.../site-packages` matching container `(major, minor)` Python version."""
    if py_ver is None:
        return None
    raw_supported = cfg.get("supported_python_minors")
    if raw_supported:
        supported = [tuple(int(x) for x in v) for v in raw_supported]
    else:
        supported = [tuple(int(x) for x in cfg.get("required_python_minor", [3, 12]))]
    if py_ver not in supported:
        return None
    maj, min_v = py_ver
    candidates = [f".venv-{maj}.{min_v}"]
    if (maj, min_v) == (3, 12):
        candidates.append(".venv")
    for venv_name in candidates:
        host_site = coverup_root / venv_name / "lib" / f"python{maj}.{min_v}" / "site-packages"
        if host_site.is_dir():
            return f"/opt/coverup/{venv_name}/lib/python{maj}.{min_v}/site-packages"
    return None


def _render_coverup_bootstrap(model: ModelSpec, site_pkgs_path: str) -> str:
    """Render CoverUp runner bootstrap registering the exact model_id dynamically (no hardcoded model list)."""
    model_id_json = json.dumps(model.model_id)
    prefixed_json = json.dumps(f"openai/{model.model_id}")
    site_pkgs = json.dumps(site_pkgs_path)
    return f"""import os, sys
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
sys.path.insert(0, "/opt/coverup/repo/src")
if {site_pkgs} not in sys.path:
    sys.path.append({site_pkgs})
import litellm
_MODEL_SPEC = {{
    "max_tokens": 16384,
    "max_input_tokens": 200000,
    "input_cost_per_token": 0.0,
    "output_cost_per_token": 0.0,
    "litellm_provider": "openai",
    "mode": "chat",
    "supports_function_calling": {bool(model.supports_function_calling)!r},
}}
litellm.register_model({{
    {model_id_json}: _MODEL_SPEC,
    {prefixed_json}: _MODEL_SPEC,
}})
from coverup.coverup import main
sys.exit(main())
"""


def parse_coverup_log_usage(log_path: Path) -> TokenUsage:
    """Brace-balanced JSON extractor for CoverUp log usage blocks (handles arbitrary nesting)."""
    usage = TokenUsage()
    if not log_path.is_file():
        return usage
    txt = log_path.read_text(encoding="utf-8", errors="replace")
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
                pd = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
                cd = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
                usage.add(TokenUsage(
                    calls=1,
                    prompt_tokens=int(u.get("prompt_tokens") or u.get("input_tokens") or 0),
                    cached_tokens=int(pd.get("cached_tokens") or 0),
                    completion_tokens=int(u.get("completion_tokens") or u.get("output_tokens") or 0),
                    reasoning_tokens=int(cd.get("reasoning_tokens") or 0),
                ))
            except json.JSONDecodeError:
                pass
            pos = end
        else:
            pos = start + 1
    return usage


_COVERUP_API_ERR_RE = re.compile(
    r"(AuthenticationError|RateLimitError|APIConnectionError|ServiceUnavailableError|ChatterError|429 Too Many Requests)",
    flags=re.I,
)


def run_coverup(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    if instance.language not in cfg["languages"]:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="coverup",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason=f"language={instance.language} not in {cfg['languages']}",
        )

    _require_vendor_path(
        COVERUP_ROOT / "repo" / "src",
        "Install CoverUp into vendor/baselines/coverup/repo and .venv (see eval_harness/README.md).",
    )
    t0 = time.time()
    timeout_s = int(cfg.get("timeout_s", 480))
    patch_text = read_instance_patch_or_summary(instance)
    pkg_dir, target_src_files = infer_target_src_files(patch_text, max_files=2)

    # Clear stale files from previous runs to prevent log append double-counting and mixed tests
    coverup_log_host = out_dir / "coverup.log"
    coverup_log_host.unlink(missing_ok=True)
    gen_dir = out_dir / "generated_tests"
    if gen_dir.exists():
        shutil.rmtree(gen_dir)
    gen_dir.mkdir(exist_ok=True)

    # Note: mount ONLY vendor CoverUp read-only; copy outputs out via `docker cp` so host never gets root-owned files!
    with open_patched_container(
        instance,
        network="host",
        mounts=[(COVERUP_ROOT, "/opt/coverup", "ro")],
    ) as c:
        py_ver = c.python_version()
        site_pkgs_path = resolve_coverup_site_packages(py_ver, cfg)
        if site_pkgs_path is None:
            return MethodResult(
                id=instance.id, benchmark=instance.benchmark, model=instance.model,
                slug=instance.slug, language=instance.language, method="coverup",
                status="env_incompatible", duration_s=time.time() - t0,
                token_usage=TokenUsage(), cost_usd=0.0,
                reason=f"container python={py_ver} not supported by available CoverUp venvs under {COVERUP_ROOT}",
            )

        # Resolve actual Python package directory inside container (handles monorepos like libs/core/langchain_core)
        resolved_pkg_dir = pkg_dir
        if target_src_files:
            probe_py = (
                "import pathlib, sys\n"
                "p = pathlib.Path(sys.argv[1])\n"
                "cur = p.parent\n"
                "best = cur\n"
                "while cur != pathlib.Path('.') and (cur / '__init__.py').is_file():\n"
                "    best = cur\n"
                "    cur = cur.parent\n"
                "print(best.as_posix())\n"
            )
            rp_pkg = c.exec(f"python3 -c {shlex.quote(probe_py)} {shlex.quote(target_src_files[0])}", timeout=15)
            if rp_pkg.returncode == 0 and rp_pkg.stdout.strip():
                resolved_pkg_dir = rp_pkg.stdout.strip()
        pkg_parent_abs = str((Path(instance.workdir) / Path(resolved_pkg_dir).parent).resolve())

        # Pick active endpoint from model pool if available
        active_ep = next((ep for ep in model.endpoints if ep.channel.api_key), None) if model.endpoints else None
        eff_channel = active_ep.channel if active_ep else channel
        eff_model_id = active_ep.model_id if active_ep else model.model_id
        eff_model_spec = ModelSpec(
            name=model.name,
            channel=eff_channel.name,
            api_type=model.api_type,
            model_id=eff_model_id,
            supports_function_calling=model.supports_function_calling,
            input_usd_per_1m=model.input_usd_per_1m,
            cached_input_usd_per_1m=model.cached_input_usd_per_1m,
            output_usd_per_1m=model.output_usd_per_1m,
            max_tokens=model.max_tokens,
        )

        c.cp_text(_render_coverup_bootstrap(eff_model_spec, site_pkgs_path), "/tmp/run_coverup.py")
        tests_dir_eff = "/tmp/coverup_empty_tests"
        c.exec(f"rm -rf {tests_dir_eff} /tmp/coverup_out && mkdir -p {tests_dir_eff} /tmp/coverup_out")

        env: dict[str, str] = {
            "OPENAI_API_KEY": eff_channel.api_key,
            "PYTHONPATH": f"{pkg_parent_abs}:{instance.workdir}:{site_pkgs_path}",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        if eff_channel.base_url:
            env["OPENAI_API_BASE"] = eff_channel.base_url
            env["OPENAI_BASE_URL"] = eff_channel.base_url
        if eff_channel.proxy:
            for pk in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
                env[pk] = eff_channel.proxy

        src_args = " ".join(shlex.quote(f) for f in target_src_files)
        pytest_args = "-W ignore::pytest.PytestAssertRewriteWarning -W ignore::pytest.PytestUnraisableExceptionWarning"
        disable_flag = "--disable-failing " if bool(cfg.get("disable_failing", False)) else ""
        cmd = (
            f"timeout -k 5 {timeout_s} python3 /tmp/run_coverup.py "
            f"--package-dir {shlex.quote(resolved_pkg_dir)} --tests-dir {shlex.quote(tests_dir_eff)} "
            f"--prefix coverup_pilot --model openai/{shlex.quote(eff_model_id)} "
            f"--max-attempts {int(cfg.get('max_attempts', 3))} "
            f"--max-concurrency {int(cfg.get('max_concurrency', 2))} "
            f"--no-checkpoint --no-isolate-tests {disable_flag}"
            f"--pytest-args {shlex.quote(pytest_args)} --log-file /tmp/coverup_out/coverup.log {src_args}"
        )

        status = "ok"
        reason = ""
        try:
            r = c.exec(cmd, env=env, timeout=timeout_s + 20)
            stdout = r.stdout
            rc = r.returncode
            if rc in (124, 137):
                status = "timeout"
                reason = f"coverup hit {timeout_s}s budget"
        except subprocess.TimeoutExpired as te:
            status = "timeout"
            reason = f"coverup hit {timeout_s}s budget"
            stdout = (te.stdout or "") if isinstance(te.stdout, str) else (te.stdout or b"").decode("utf-8", "replace")
            rc = -1

        (out_dir / "coverup_stdout.txt").write_text(stdout, encoding="utf-8")
        # Copy coverup.log and generated tests to host via docker cp (preserving host user ownership)
        if c.exec("test -f /tmp/coverup_out/coverup.log").returncode == 0:
            c.cp_from("/tmp/coverup_out/coverup.log", coverup_log_host)

        gen_paths = [
            l.strip()
            for l in c.exec(f"find {tests_dir_eff} -maxdepth 3 -name 'test_coverup_pilot*.py'").stdout.splitlines()
            if l.strip().endswith(".py")
        ]
        generated = {gp: gen_dir / Path(gp).relative_to(tests_dir_eff) for gp in gen_paths}
        for gp, local_path in generated.items():
            local_path.parent.mkdir(parents=True, exist_ok=True)
            c.cp_from(gp, local_path)

        parsed = PytestRun(issue="not_run")
        if gen_paths:
            log, parsed = run_generated_pytest(
                c, gen_paths, timeout_s=120, pythonpath=f"{pkg_parent_abs}:{instance.workdir}"
            )
            (out_dir / "pytest_on_buggy.txt").write_text(log, encoding="utf-8")
            if parsed.issue == "timeout":
                status = "timeout"
                reason = "coverup post-run pytest exceeded 120s"

    usage = parse_coverup_log_usage(coverup_log_host)
    cost_usd = model.compute_cost_usd(usage)
    local_gen_files = sorted(generated.values())
    gen_bytes = sum(p.stat().st_size for p in local_gen_files)

    if status == "ok" and rc != 0 and not local_gen_files:
        if is_insufficient_balance_text(stdout):
            raise InsufficientBalanceError(
                f"CoverUp insufficient balance for {model.name} (rc={rc}): {stdout[-300:]}",
                usage=usage,
                cost_usd=cost_usd,
            )
        if _COVERUP_API_ERR_RE.search(stdout):
            raise LLMAPIError(
                f"CoverUp API error (rc={rc}): {stdout[-300:]}",
                usage=usage,
                cost_usd=cost_usd,
            )
        if rc == 2:
            status = "env_incompatible"
        reason = f"coverup_exit_rc={rc}"

    # Evaluate gold F2P whenever generated tests exist and failed on c_buggy (even if CoverUp hit time cap)
    gold_eval = evaluate_pytest_files_on_gold(instance, generated, parsed, extra_pythonpath=pkg_parent_abs)
    return MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="coverup",
        status=status,
        duration_s=time.time() - t0,
        token_usage=usage,
        cost_usd=cost_usd,
        buggy_signal_count=len(parsed.failed_tests),
        buggy_passed_count=parsed.passed,
        generated_artifact_bytes=gen_bytes,
        gold_eval=gold_eval,
        reason=reason,
        details={
            "returncode": rc,
            "generated_test_files": [str(p.relative_to(gen_dir)) for p in local_gen_files],
            "pytest_counts": parsed.to_dict(),
        },
    )
