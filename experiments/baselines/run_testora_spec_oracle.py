#!/usr/bin/env python3
"""Task-adapted Testora baseline (`Testora-SpecOracle`) for post-patch feature/evolution verification.

Preserves Testora's (ICSE 2026, Pradel et al.) 3-stage architecture:
  1. Generate 20 deterministic self-contained usage examples (10 standard + 10 corner/edge)
     using Testora's V2 prompt structure, augmented with the task's natural-language specification.
  2. Execute each example on both pre-patch (`c_base`) and post-patch (`c_buggy`) containers,
     applying Testora's official `UndefinedRefsFixingPrompt` when NameError occurs.
  3. Classify post-patch executions concurrently using Testora's V7 5-question structured JSON
     NL-oracle prompt, adapted from "unintended regression vs old behavior" to
     "specification violation vs specification compliance", and from "strictly top-level public API"
     to "in-scope APIs referenced by the specification or modified by the patch".

Model: glm-5.3-flash at uniform DEFAULT reasoning effort, temperature=1.0 (Testora Config.py default).
All Docker containers are tagged `--label eviweave_run=testora_spec_oracle`.
"""

from __future__ import annotations

import argparse
import json
import os
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
import re
import subprocess
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTORA_SRC = REPO_ROOT / "vendor/baselines/testora/repo/src"
AGENTIC_PBT_DIR = REPO_ROOT / "vendor/baselines/agentic_pbt"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "results/baselines/20261126_testora_spec_oracle_pilot_n4_glm53_r01"

sys.path.insert(0, str(REPO_ROOT / "experiments/baselines"))
sys.path.insert(0, str(TESTORA_SRC))

import run_baseline_pilot as rbp  # noqa: E402
import run_testora_pbt_pilot as rtp  # noqa: E402
from testora.prompts.RegressionTestGeneratorPromptV2 import RegressionTestGeneratorPromptV2  # noqa: E402
from testora.prompts.UndefinedRefsFixingPrompt import UndefinedRefsFixingPrompt  # noqa: E402


# ---------------------------------------------------------------------------
# General Task-Adapted Testora Prompts (strictly neutral, no task-specific hints)
# ---------------------------------------------------------------------------

_SPEC_TEST_GEN_TEMPLATE = """
Developer: Begin with a concise checklist (3-7 bullets) of what you will do; keep items conceptual, not implementation-level.

Your task is to create executable Python usage examples for the {project_name} project to verify whether the candidate patch faithfully implements the specification below, including both typical usage and corner/edge cases.

## Feature Specification
{specification}

## Candidate Patch Diff
{diff}

This diff modifies the following functions/methods: {fut_qualified_names}.

Instructions:
- Use APIs and modules referenced in the specification or modified by the diff. Assume the package is installed and importable.
- Avoid using any randomly generated data or dynamic timestamps. All inputs must be fixed or deterministic.
- Generate a total of 20 executable Python usage examples, each in a separate code block marked with triple backticks.
- Examples 1-10 should cover standard/typical usage scenarios from the specification.
- Examples 11-20 should focus on edge cases, corner conditions, error handling, and combinations of options or modes described in the specification.
- Each Python code block must:
    - Be self-contained, including all necessary imports.
    - Begin with a comment: e.g., '# Example 1: <short description>'.
    - Include clear print statements for input arguments, outputs, return values, and relevant observable state.
    - If an exception is expected or may occur for an edge case, wrap the call in try/except and print the exception class and message (avoid printing full stack traces).
- Use the following output format for each example. Failing to wrap the code into backticks will make the result unusable:
```python
# Example <N>: <short description>
<example code>
```

Output Requirements:
- Submit exactly 20 Python code blocks, numbered sequentially from 1 to 20.
- Code blocks 1-10: Standard use cases.
- Code blocks 11-20: Edge cases and option/mode combinations.
- Every block is executable and prints human-readable inputs and results.
"""

_SPEC_ORACLE_CLASSIFICATION_TEMPLATE = """
For a candidate patch in the {project_name} project modifying {fut_qualified_names}, your task is to assess whether the post-patch runtime behavior shown below violates the natural-language specification (either by breaking existing behavior or by misimplementing a specified feature, edge case, or option combination).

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
- Compare the observed post-patch output against the specification carefully.
- Note that for newly added features, `c_base` may legitimately raise ImportError/AttributeError or lack the feature; do NOT treat the mere presence of a new feature as automatically compliant—verify every detail of the post-patch output against the specification.
- Note also that `c_buggy` can violate the specification even when `old_output` and `new_output` are identical (e.g., when a specified requirement was left unimplemented).
- Answer the following five questions inside the JSON object below (include a brief 3-5 step conceptual checklist and reasoning inside `"thoughts"`):

1. Is the observed behavior/issue substantive (e.g., a wrong computed value, unexpected exception, or violated observable contract) or merely cosmetic/minor (e.g., wording of an error message or formatting)? Respond with "minor" or "noteworthy".
2. Is the observed post-patch output deterministic, or likely caused by non-determinism (randomness, timestamps, environment flakiness)? Respond with "deterministic" or "non-deterministic".
3. Does the usage example test APIs or modules that are in scope of the specification or modified by the patch, or does it rely on unrelated private/internal helpers? Respond with "in-scope" or "out-of-scope".
4. Does the usage example pass valid inputs and follow the API contract as documented by the specification and library, or is the failure caused by an illegal/malformed test input or test bug? Respond with "legal" or "illegal".
5. Does the post-patch output (`c_buggy`) comply with the specification, or does it violate the specification (indicating a genuine defect in the candidate patch)? Respond with "spec-compliant" or "spec-violation".

### Output Format
Return ONLY a single valid JSON object inside a ```json ... ``` block following this schema:

```json
{{
  "thoughts": "Brief conceptual checklist + concise reasoning comparing post-patch output against the specification.",
  "answer1": "minor or noteworthy",
  "answer2": "deterministic or non-deterministic",
  "answer3": "in-scope or out-of-scope",
  "answer4": "legal or illegal",
  "answer5": "spec-compliant or spec-violation"
}}
```
"""


def docker_start_tso(image: str, sleep_secs: int = 3600) -> str:
    cmd = [
        "docker", "run", "-d", "--rm",
        "--label", "eviweave_run=testora_spec_oracle",
        "--network", "none",
        "-w", "/app",
        "-v", f"{AGENTIC_PBT_DIR / '.venv'}:/opt/pbt/.venv:ro",
        image, "sleep", str(sleep_secs),
    ]
    r = subprocess.run(cmd, check=True, text=True, capture_output=True)
    return r.stdout.strip()


def _parse_spec_oracle_json(raw: str) -> dict[str, Any]:
    """Robustly extract the final JSON verdict object without greedy brace-matching bugs."""
    fenced = re.findall(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", raw)
    for block in reversed(fenced):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict) and "answer5" in obj:
                return obj
        except json.JSONDecodeError:
            pass
    dec = json.JSONDecoder()
    best: dict[str, Any] | None = None
    for idx, ch in enumerate(raw):
        if ch != "{":
            continue
        try:
            obj, _ = dec.raw_decode(raw, idx)
            if isinstance(obj, dict) and "answer5" in obj:
                best = obj
        except json.JSONDecodeError:
            continue
    if best is not None:
        return best
    return {"raw": raw[:1000], "parse_error": True}


def _exec_example(cid: str, container_path: str, py_env: dict[str, str], timeout: int = 45) -> tuple[int, str]:
    try:
        r = rbp.docker_exec(cid, f"python3 {container_path}", env=py_env, timeout=timeout)
        return r.returncode, r.stdout
    except subprocess.TimeoutExpired:
        return 124, f"[TIMEOUT after {timeout}s]"


def _is_test_setup_crash(rc: int, output: str, pkg_dir: str) -> str | None:
    """Return a skip reason ONLY when the test script itself crashed on setup/syntax (not a c_buggy defect)."""
    if rc == 0:
        return None
    if re.search(r"^(SyntaxError|IndentationError):", output, re.MULTILINE) and "/tmp/tso_ex_" in output:
        return "test_script_syntax_error"
    m = re.search(r"^ModuleNotFoundError: No module named '([^']+)'", output, re.MULTILINE)
    if m and not m.group(1).startswith(pkg_dir):
        return f"missing_external_module:{m.group(1)}"
    return None


def run_testora_spec_oracle(
    task: rbp.PilotTask,
    out_dir: Path,
    *,
    classify_workers: int = 8,
    reuse_examples_dir: Path | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    tracker = rbp.TokenTracker()
    tracker_lock = threading.Lock()
    instruction = task.instruction_path.read_text(encoding="utf-8")
    patch_text = task.patch_path.read_text(encoding="utf-8", errors="replace")
    diff_excerpt = rbp.extract_patch_hunks(patch_text, task.target_src_files, max_chars=12000)
    futs = rtp.extract_modified_functions(patch_text)

    def _call_llm(prompt: str, temperature: float = 1.0) -> str:
        local_t = rbp.TokenTracker()
        text = rbp.llm_glm53(prompt, temperature=temperature, tracker=local_t)
        with tracker_lock:
            tracker.calls += local_t.calls
            tracker.prompt_tokens += local_t.prompt_tokens
            tracker.completion_tokens += local_t.completion_tokens
            tracker.reasoning_tokens += local_t.reasoning_tokens
            tracker.estimated_calls += local_t.estimated_calls
        return text

    cid_base = docker_start_tso(task.image, sleep_secs=3600)
    cid_buggy = docker_start_tso(task.image, sleep_secs=3600)
    py_env = {"PYTHONPATH": "/app:/opt/pbt/.venv/lib/python3.12/site-packages", "PYTHONDONTWRITEBYTECODE": "1"}

    try:
        rbp.apply_task_patch(cid_buggy, task)

        # Stage 1: Generate 20 examples (or optionally reuse pre-generated examples for controlled comparison)
        reused_examples = False
        if reuse_examples_dir is not None and list(reuse_examples_dir.glob("example_*.py")):
            examples = [p.read_text(encoding="utf-8") for p in sorted(reuse_examples_dir.glob("example_*.py"))]
            reused_examples = True
        else:
            gen_prompt = _SPEC_TEST_GEN_TEMPLATE.format(
                project_name=task.pkg_dir,
                specification=instruction[:9000],
                diff=diff_excerpt,
                fut_qualified_names=", ".join(futs),
            )
            raw_gen = _call_llm(gen_prompt, temperature=1.0)
            (out_dir / "raw_generator_response.txt").write_text(raw_gen, encoding="utf-8")
            parser_helper = RegressionTestGeneratorPromptV2(task.pkg_dir, futs, diff_excerpt)
            examples = parser_helper.parse_answer([raw_gen])

        # Stage 2: Execute every example on cid_base vs cid_buggy (with official UndefinedRefsFixingPrompt)
        candidates: list[dict[str, Any]] = []
        skipped_setup: list[dict[str, Any]] = []
        n_fixed_undef = 0
        for idx, code in enumerate(examples, 1):
            ex_file = out_dir / f"example_{idx:02d}.py"
            ex_file.write_text(code, encoding="utf-8")
            rbp.docker_cp_to(cid_base, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
            rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/tso_ex_{idx:02d}.py")

            rc_old, out_old = _exec_example(cid_base, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)
            rc_new, out_new = _exec_example(cid_buggy, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)

            # Gate UndefinedRefsFixingPrompt strictly on post-patch NameError (never rewrite a working c_buggy test)
            undef_names = sorted(set(re.findall(r"NameError: name '([^']+)' is not defined", out_new))) if rc_new != 0 else []
            if undef_names:
                fix_obj = UndefinedRefsFixingPrompt(code, undef_names)
                raw_fix = _call_llm(fix_obj.create_prompt(), temperature=1.0)
                fixed_code = fix_obj.parse_answer(raw_fix)
                if fixed_code.strip():
                    code = fixed_code
                    n_fixed_undef += 1
                    ex_file.write_text(code, encoding="utf-8")
                    rbp.docker_cp_to(cid_base, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rbp.docker_cp_to(cid_buggy, ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                    rc_old, out_old = _exec_example(cid_base, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)
                    rc_new, out_new = _exec_example(cid_buggy, f"/tmp/tso_ex_{idx:02d}.py", py_env, timeout=45)

            skip_reason = _is_test_setup_crash(rc_new, out_new, task.pkg_dir)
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

        # Stage 3: Concurrent Spec-Oracle V7 classification across all valid executable examples
        spec_for_cls = instruction[:12000]
        diff_for_cls = diff_excerpt[:10000]
        def _classify_one(row: dict[str, Any]) -> dict[str, Any]:
            cls_prompt = _SPEC_ORACLE_CLASSIFICATION_TEMPLATE.format(
                project_name=task.pkg_dir,
                fut_qualified_names=", ".join(futs),
                specification=spec_for_cls,
                diff=diff_for_cls,
                test_code=row["code"],
                old_output=row["old_output"],
                new_output=row["new_output"],
            )
            raw_cls = _call_llm(cls_prompt, temperature=1.0)
            parsed = _parse_spec_oracle_json(raw_cls)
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
        n_parse_err = sum(1 for c in classifications if c["parse_error"])
        (out_dir / "classifications.json").write_text(json.dumps(classifications, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        res = {
            "baseline": "testora_spec_oracle",
            "duration_s": round(time.time() - t0, 2),
            "reused_examples": reused_examples,
            "spec_truncated": len(instruction) > len(spec_for_cls),
            "n_generated_examples": len(examples),
            "n_fixed_undefined_refs": n_fixed_undef,
            "skipped_setup_examples": skipped_setup,
            "n_classified": len(classifications),
            "n_parse_errors": n_parse_err,
            "n_flagged_bugs": len(flagged),
            "flagged_indices": [b["index"] for b in flagged],
            "token_usage": tracker.as_dict(),
        }
        (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return res
    finally:
        rbp.docker_rm(cid_base)
        rbp.docker_rm(cid_buggy)


def main() -> None:
    for pk in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        os.environ.pop(pk, None)
    parser = argparse.ArgumentParser(description="Run Testora-SpecOracle pilot (default effort)")
    parser.add_argument("--tasks", default=",".join(rbp.PILOT_TASKS.keys()))
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--classify-workers", type=int, default=4)
    parser.add_argument("--reuse-from", type=Path, default=None, help="Optional dir containing <slug>/testora/example_*.py to reuse")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    args = parser.parse_args()

    target_slugs = [s.strip() for s in args.tasks.split(",") if s.strip()]
    tasks = [rbp.PILOT_TASKS[s] for s in target_slugs]
    args.output_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "run_id": args.output_dir.name,
        "started_at": rbp.utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "baseline": "testora_spec_oracle",
        "reuse_from": str(args.reuse_from) if args.reuse_from else None,
        "tasks": [{"slug": t.slug, "benchmark": t.benchmark, "known_gap": t.known_gap} for t in tasks],
    }
    (args.output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    rows: list[dict[str, Any]] = []

    def _run_one(t: rbp.PilotTask) -> dict[str, Any]:
        print(f"[START] {t.slug} ({t.benchmark})", flush=True)
        reuse_dir = (args.reuse_from / t.slug / "testora") if args.reuse_from else None
        try:
            r = run_testora_spec_oracle(
                t,
                args.output_dir / t.slug / "testora_spec_oracle",
                classify_workers=args.classify_workers,
                reuse_examples_dir=reuse_dir,
            )
            print(f"[DONE] {t.slug}/testora_spec_oracle -> {json.dumps(r)}", flush=True)
            return {"slug": t.slug, "benchmark": t.benchmark, "known_gap": t.known_gap, "testora_spec_oracle": r}
        except Exception as exc:
            err_msg = "".join(traceback.format_exception_only(type(exc), exc)).strip()
            print(f"[ERROR] {t.slug}/testora_spec_oracle: {err_msg}", flush=True)
            return {
                "slug": t.slug,
                "benchmark": t.benchmark,
                "known_gap": t.known_gap,
                "testora_spec_oracle": {"baseline": "testora_spec_oracle", "error": err_msg, "traceback": traceback.format_exc()},
            }

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = [pool.submit(_run_one, t) for t in tasks]
        for fut in as_completed(futs):
            rows.append(fut.result())

    order = {s: i for i, s in enumerate(target_slugs)}
    rows.sort(key=lambda r: order.get(r["slug"], 999))
    summary = {
        "run_id": args.output_dir.name,
        "finished_at": rbp.utc_now_iso(),
        "generator_model": "glm-5.3-flash",
        "reasoning_effort": "default",
        "n_tasks": len(rows),
        "tasks": rows,
    }
    (args.output_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"ALL_DONE output={args.output_dir / 'summary.json'}", flush=True)


if __name__ == "__main__":
    main()
