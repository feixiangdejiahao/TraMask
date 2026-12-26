#!/usr/bin/env python3
"""Air-gapped offline file-transfer bridge for `testora_spec_oracle` and `llm_acts`.

Reuses `eval_harness.methods.baselines` templates, parsers, NIST ACTS 3.2 execution,
and Docker evaluation helpers verbatim so offline intranet runs are 100% equivalent
to live `eval_harness` runs and emit identical `runs/` artifacts and `results.jsonl`.

Workflow:
  1. `prepare`: Extract Docker context for `llm_acts` and export Round 1 requests
     (both `testora_spec_oracle` Stage 1 and `llm_acts` Stage 1 combined).
  2. Transfer `<out_dir>/batches/round_1/requests.jsonl` + `intranet_batch_infer.py`
     into the intranet server and run inference -> `responses.jsonl`.
  3. `step --round k --responses ...`: Ingest responses, execute local Docker checks
     and NIST ACTS, finalize completed tasks, and emit `batches/round_{k+1}/requests.jsonl`
     until 0 pending requests remain.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import gzip
import hashlib
import json
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from eval_harness.docker_env import (
    DockerContainer,
    discover_existing_tests,
    evaluate_pytest_on_gold,
    infer_target_src_files,
    open_patched_container,
    read_instance_patch_or_summary,
    run_generated_pytest,
)
from eval_harness.manifest import load_manifest, load_methods_config
from eval_harness.methods.baselines import (
    ACTS_JAR,
    _ACTS_GROUNDED_TEST_PROMPT,
    _ACTS_MODEL_PROMPT,
    _ACTS_REPAIR_PROMPT,
    _SPEC_ORACLE_CLASSIFICATION_TEMPLATE,
    _SPEC_TEST_GEN_TEMPLATE,
    _exec_python_example,
    _is_test_setup_crash,
    _load_testora_undef_fixer,
    _normalize_runtime_output,
    _parse_python_blocks,
    _parse_spec_oracle_json,
    _require_vendor_path,
    extract_modified_functions,
    extract_patch_hunks,
    is_valid_testora_gold_divergence,
    strip_code_fences,
)
from eval_harness.pytest_evidence import PytestRun
from eval_harness.schema import GoldEvalResult, MethodResult, TaskInstance, TokenUsage

SUPPORTED_METHODS = ("testora_spec_oracle", "llm_acts")


def _compute_cost_usd(usage: TokenUsage, pricing: tuple[float, float, float]) -> float:
    in_p, cached_p, out_p = pricing
    uncached = max(0, usage.prompt_tokens - usage.cached_tokens)
    return round(
        (uncached * in_p + usage.cached_tokens * cached_p + usage.completion_tokens * out_p) / 1_000_000.0,
        6,
    )


def _usage_from_dict(d: dict[str, Any]) -> TokenUsage:
    return TokenUsage(
        calls=int(d.get("calls", 0)),
        prompt_tokens=int(d.get("prompt_tokens", 0)),
        cached_tokens=int(d.get("cached_tokens", 0)),
        completion_tokens=int(d.get("completion_tokens", 0)),
        reasoning_tokens=int(d.get("reasoning_tokens", 0)),
    )


def _add_response_usage(state: dict[str, Any], resp: dict[str, Any]) -> None:
    u = state.setdefault("usage", TokenUsage().to_dict())
    ru = resp.get("usage") or {}
    u["calls"] = int(u.get("calls", 0)) + 1
    u["prompt_tokens"] = int(u.get("prompt_tokens", 0)) + int(ru.get("prompt_tokens") or 0)
    u["cached_tokens"] = int(u.get("cached_tokens", 0)) + int(ru.get("cached_tokens") or 0)
    u["completion_tokens"] = int(u.get("completion_tokens", 0)) + int(ru.get("completion_tokens") or 0)
    u["reasoning_tokens"] = int(u.get("reasoning_tokens", 0)) + int(ru.get("reasoning_tokens") or 0)
    state["llm_duration_s"] = float(state.get("llm_duration_s", 0.0)) + float(resp.get("duration_s") or 0.0)


def _payload_sha256(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _normalize_response_row(row: dict[str, Any]) -> dict[str, Any]:
    """Accept both `remote_runner` (`job_id` + `response`) and flat (`request_id` + `content`) rows."""
    if "job_id" in row:
        rid = str(row["job_id"])
        http_status = int(row.get("http_status") or 0)
        resp_obj = row.get("response") if isinstance(row.get("response"), dict) else {}
        choices = resp_obj.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}
        content = str(msg.get("content") or "")
        err = row.get("error") or (None if http_status == 200 else f"HTTP {http_status}")
        if not err and not content.strip():
            err = "empty_content"
        raw_u = resp_obj.get("usage") if isinstance(resp_obj.get("usage"), dict) else {}
        sum_u = row.get("usage") if isinstance(row.get("usage"), dict) else {}
        pd = raw_u.get("prompt_tokens_details") or {}
        cd = raw_u.get("completion_tokens_details") or {}
        usage = {
            "prompt_tokens": int(raw_u.get("prompt_tokens") or sum_u.get("prompt") or 0),
            "cached_tokens": int(pd.get("cached_tokens") or 0),
            "completion_tokens": int(raw_u.get("completion_tokens") or sum_u.get("completion") or 0),
            "reasoning_tokens": int(cd.get("reasoning_tokens") or sum_u.get("reasoning") or 0),
        }
        return {
            "request_id": rid,
            "content": content,
            "error": err if err else None,
            "usage": usage,
            "duration_s": float(row.get("elapsed_seconds") or 0.0),
        }
    return {
        "request_id": str(row["request_id"]),
        "content": str(row.get("content") or ""),
        "error": row.get("error"),
        "usage": row.get("usage") or {},
        "duration_s": float(row.get("duration_s") or 0.0),
    }


def _load_responses(path: Path) -> dict[str, dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    opener = gzip.open if path.suffix == ".gz" else Path.open
    with opener(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            norm = _normalize_response_row(json.loads(line))
            rid = norm["request_id"]
            # Keep successful response over any earlier failed retry line in an appended jsonl
            prev = by_id.get(rid)
            if prev is None or (prev.get("error") is not None and norm.get("error") is None):
                by_id[rid] = norm
    return by_id


def _state_path(out_dir: Path, instance_id: str, method: str) -> Path:
    return out_dir / "runs" / instance_id / method / "offline_state.json"


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _make_req(
    *,
    request_id: str,
    instance: TaskInstance,
    method: str,
    kind: str,
    prompt: str,
    temperature: float,
    max_tokens: int,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "instance_id": instance.id,
        "benchmark": instance.benchmark,
        "model": instance.model,
        "slug": instance.slug,
        "method": method,
        "kind": kind,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "meta": meta or {},
    }


def _write_result_json(
    out_dir: Path,
    instance: TaskInstance,
    method: str,
    result: MethodResult,
) -> dict[str, Any]:
    method_dir = out_dir / "runs" / instance.id / method
    result.artifact_dir = str(method_dir.relative_to(out_dir))
    result.has_gold_patch = bool(instance.gold_patch_path and instance.gold_patch_path.is_file())
    flat = result.to_flat_dict()
    (method_dir / "result.json").write_text(json.dumps(flat, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return flat


def _refresh_results_jsonl(out_dir: Path, manifest: list[TaskInstance], methods: list[str]) -> int:
    rows: list[dict[str, Any]] = []
    for inst in manifest:
        for method in methods:
            rf = out_dir / "runs" / inst.id / method / "result.json"
            if rf.is_file():
                rows.append(json.loads(rf.read_text(encoding="utf-8")))
    out_file = out_dir / "results.jsonl"
    out_file.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )
    return len(rows)


# ---------------------------------------------------------------------------
# Prepare Stage (Round 1)
# ---------------------------------------------------------------------------

def _prepare_testora(
    instance: TaskInstance,
    cfg: dict[str, Any],
    out_dir: Path,
    max_tokens: int,
) -> dict[str, Any]:
    sp = _state_path(out_dir, instance.id, "testora_spec_oracle")
    if sp.is_file():
        st = json.loads(sp.read_text(encoding="utf-8"))
        if st.get("pending_requests"):
            return st["pending_requests"][0]
        return {}

    instruction = instance.instruction_path.read_text(encoding="utf-8")
    patch_text = read_instance_patch_or_summary(instance)
    pkg_dir, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = extract_patch_hunks(patch_text, target_src_files, max_chars=12000)
    fut_names = extract_modified_functions(patch_text) or list(target_src_files)
    num_examples = int(cfg.get("num_examples", 20))
    temperature = float(cfg.get("temperature", 1.0))
    max_spec_chars = cfg.get("max_spec_chars")
    spec_text = instruction[: int(max_spec_chars)] if max_spec_chars else instruction

    gen_prompt = _SPEC_TEST_GEN_TEMPLATE.format(
        project_name=pkg_dir,
        specification=spec_text,
        diff=diff_excerpt,
        fut_qualified_names=", ".join(fut_names),
        num_examples=num_examples,
    )
    req = _make_req(
        request_id=f"{instance.id}__tso__gen",
        instance=instance,
        method="testora_spec_oracle",
        kind="tso_gen",
        prompt=gen_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    state = {
        "instance_id": instance.id,
        "method": "testora_spec_oracle",
        "stage": "await_gen",
        "pkg_dir": pkg_dir,
        "target_src_files": list(target_src_files),
        "diff_excerpt": diff_excerpt,
        "fut_names": fut_names,
        "spec_text": spec_text,
        "n_generated": 0,
        "n_fixed_undef": 0,
        "examples_raw": {},
        "pending_fix_meta": {},
        "candidates": {},
        "skipped_setup": [],
        "classifications": {},
        "pending_requests": [req],
        "usage": TokenUsage().to_dict(),
        "llm_duration_s": 0.0,
        "local_duration_s": 0.0,
    }
    _save_state(sp, state)
    return req


def _prepare_llm_acts(
    instance: TaskInstance,
    cfg: dict[str, Any],
    out_dir: Path,
    max_tokens: int,
) -> dict[str, Any]:
    sp = _state_path(out_dir, instance.id, "llm_acts")
    if sp.is_file():
        st = json.loads(sp.read_text(encoding="utf-8"))
        if st.get("pending_requests"):
            return st["pending_requests"][0]
        return {}

    t0 = time.time()
    instruction = instance.instruction_path.read_text(encoding="utf-8")
    patch_text = read_instance_patch_or_summary(instance)
    _, target_src_files = infer_target_src_files(patch_text)
    diff_excerpt = extract_patch_hunks(patch_text, target_src_files, max_chars=10000)
    max_spec_chars = cfg.get("max_spec_chars")
    spec_text = instruction[: int(max_spec_chars)] if max_spec_chars else instruction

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

    ipm_prompt = _ACTS_MODEL_PROMPT.format(instruction=spec_text, patch_diff=diff_excerpt)
    req = _make_req(
        request_id=f"{instance.id}__acts__ipm_0",
        instance=instance,
        method="llm_acts",
        kind="acts_ipm",
        prompt=ipm_prompt,
        temperature=0.0,
        max_tokens=max_tokens,
        meta={"ipm_try": 0},
    )
    state = {
        "instance_id": instance.id,
        "method": "llm_acts",
        "stage": "await_ipm",
        "ipm_try": 0,
        "diff_excerpt": diff_excerpt,
        "spec_text": spec_text,
        "source_ctx": source_ctx,
        "test_ctx": test_ctx,
        "ca_rows_count": 0,
        "repair_round": 0,
        "repair_history": [],
        "current_test_code": "",
        "pending_requests": [req],
        "usage": TokenUsage().to_dict(),
        "llm_duration_s": 0.0,
        "local_duration_s": round(time.time() - t0, 2),
    }
    _save_state(sp, state)
    return req


# ---------------------------------------------------------------------------
# Step Advancement (Round k -> Round k+1)
# ---------------------------------------------------------------------------

def _classify_req_for_candidate(
    instance: TaskInstance,
    state: dict[str, Any],
    cand: dict[str, Any],
    temperature: float,
    max_tokens: int,
) -> dict[str, Any]:
    cls_prompt = _SPEC_ORACLE_CLASSIFICATION_TEMPLATE.format(
        project_name=state["pkg_dir"],
        fut_qualified_names=", ".join(state["fut_names"]),
        specification=state["spec_text"],
        diff=state["diff_excerpt"][:10000],
        test_code=cand["code"],
        old_output=cand["old_output"],
        new_output=cand["new_output"],
    )
    return _make_req(
        request_id=f"{instance.id}__tso__cls_{cand['index']:02d}",
        instance=instance,
        method="testora_spec_oracle",
        kind="tso_classify",
        prompt=cls_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        meta={"index": cand["index"]},
    )


def _finalize_testora(
    instance: TaskInstance,
    state: dict[str, Any],
    cfg: dict[str, Any],
    out_dir: Path,
    pricing: tuple[float, float, float],
) -> None:
    t0 = time.time()
    method_dir = out_dir / "runs" / instance.id / "testora_spec_oracle"
    exec_timeout = int(cfg.get("exec_timeout_s", 45))
    classifications = sorted(state["classifications"].values(), key=lambda c: c["index"])
    flagged = [c for c in classifications if c["flagged_spec_violation"]]
    (method_dir / "classifications.json").write_text(
        json.dumps(classifications, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    gold_eval = GoldEvalResult(
        ungraded_items={f"example_{row['index']:02d}": f"delivered_{row['reason']}" for row in state["skipped_setup"]}
    )
    gold_eval.ungraded_items.update({
        f"example_{row['index']:02d}": "classification_parse_error"
        for row in classifications
        if row["parse_error"]
    })
    if flagged and instance.gold_patch_path and instance.gold_patch_path.is_file():
        gold_eval.evaluated = True
        gold_rows: list[dict[str, Any]] = []
        with DockerContainer(instance.image, workdir=instance.workdir) as c_gold:
            c_gold.apply_patch(instance.gold_patch_path, label=f"{instance.slug}:gold")
            for fc in flagged:
                idx = fc["index"]
                ex_file = method_dir / f"example_{idx:02d}.py"
                c_gold.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                rc_g, out_g = _exec_python_example(c_gold, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                orig = state["candidates"][str(idx)]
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
        (method_dir / "gold_checks.json").write_text(json.dumps(gold_rows, indent=2) + "\n", encoding="utf-8")
    elif flagged:
        gold_eval.ungraded_items.update({f"example_{fc['index']:02d}": "reference_unavailable" for fc in flagged})

    state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
    usage = _usage_from_dict(state["usage"])
    examples_bytes = sum(len(str(code).encode("utf-8")) for code in state["examples_raw"].values())
    res = MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="testora_spec_oracle",
        status="ok",
        duration_s=float(state.get("llm_duration_s", 0.0)) + float(state.get("local_duration_s", 0.0)),
        token_usage=usage,
        cost_usd=_compute_cost_usd(usage, pricing),
        buggy_signal_count=len(flagged),
        buggy_passed_count=sum(not c["parse_error"] and not c["flagged_spec_violation"] for c in classifications),
        generated_artifact_bytes=examples_bytes,
        gold_eval=gold_eval,
        details={
            "n_generated": int(state["n_generated"]),
            "n_classified": len(classifications),
            "n_fixed_undef": int(state["n_fixed_undef"]),
            "n_skipped_setup": len(state["skipped_setup"]),
            "n_json_parse_errors": sum(1 for c in classifications if c["parse_error"]),
            "flagged_indices": [c["index"] for c in flagged],
        },
    )
    _write_result_json(out_dir, instance, "testora_spec_oracle", res)
    state["stage"] = "done"
    state["pending_requests"] = []


def _advance_testora(
    instance: TaskInstance,
    cfg: dict[str, Any],
    out_dir: Path,
    responses: dict[str, dict[str, Any]],
    max_tokens: int,
    pricing: tuple[float, float, float],
) -> list[dict[str, Any]]:
    sp = _state_path(out_dir, instance.id, "testora_spec_oracle")
    state = json.loads(sp.read_text(encoding="utf-8"))
    if state["stage"] == "done":
        return []

    t0 = time.time()
    method_dir = out_dir / "runs" / instance.id / "testora_spec_oracle"
    exec_timeout = int(cfg.get("exec_timeout_s", 45))
    temperature = float(cfg.get("temperature", 1.0))
    UndefinedRefsFixingPrompt = _load_testora_undef_fixer()

    next_reqs: list[dict[str, Any]] = []
    ready_fixes: list[tuple[int, str]] = []

    for req in state["pending_requests"]:
        rid = req["request_id"]
        resp = responses.get(rid)
        if resp is None or resp.get("error") is not None or not str(resp.get("content") or "").strip():
            # Keep pending so it retries in the next round
            next_reqs.append(req)
            continue
        _add_response_usage(state, resp)
        kind = req["kind"]
        raw = str(resp["content"])

        if kind == "tso_gen":
            (method_dir / "raw_generator_response.txt").write_text(raw, encoding="utf-8")
            examples = _parse_python_blocks(raw)
            state["n_generated"] = len(examples)
            state["examples_raw"] = {str(i): code for i, code in enumerate(examples, 1)}
            if examples:
                with DockerContainer(instance.image, workdir=instance.workdir) as c_base, open_patched_container(instance) as c_buggy:
                    for idx, code in enumerate(examples, 1):
                        ex_file = method_dir / f"example_{idx:02d}.py"
                        ex_file.write_text(code, encoding="utf-8")
                        c_base.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                        c_buggy.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                        rc_old, out_old = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                        rc_new, out_new = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)

                        tb_files = re.findall(r'File "([^"]+)"', out_new)
                        script_origin_err = bool(tb_files) and tb_files[-1].startswith("/tmp/tso_ex_")
                        undef = (
                            sorted(set(re.findall(r"NameError: name '([^']+)' is not defined", out_new)))
                            if (rc_new != 0 and script_origin_err)
                            else []
                        )
                        if undef:
                            fix_obj = UndefinedRefsFixingPrompt(code, undef)
                            state["pending_fix_meta"][str(idx)] = {"code": code, "undef": undef}
                            next_reqs.append(
                                _make_req(
                                    request_id=f"{instance.id}__tso__fix_{idx:02d}",
                                    instance=instance,
                                    method="testora_spec_oracle",
                                    kind="tso_fix_undef",
                                    prompt=fix_obj.create_prompt(),
                                    temperature=temperature,
                                    max_tokens=max_tokens,
                                    meta={"index": idx},
                                )
                            )
                            continue

                        skip_reason = _is_test_setup_crash(rc_new, out_new, state["pkg_dir"])
                        if skip_reason:
                            state["skipped_setup"].append({"index": idx, "reason": skip_reason})
                            continue

                        rc_old2, out_old2 = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                        rc_new2, out_new2 = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                        if (
                            _normalize_runtime_output(rc_old, out_old) != _normalize_runtime_output(rc_old2, out_old2)
                            or _normalize_runtime_output(rc_new, out_new) != _normalize_runtime_output(rc_new2, out_new2)
                        ):
                            state["skipped_setup"].append({"index": idx, "reason": "non_deterministic"})
                            continue

                        cand = {
                            "index": idx,
                            "rc_old": rc_old,
                            "rc_new": rc_new,
                            "raw_out_new": out_new,
                            "old_output": f"[rc={rc_old}]\n{out_old[:3000]}",
                            "new_output": f"[rc={rc_new}]\n{out_new[:3000]}",
                            "code": code,
                        }
                        state["candidates"][str(idx)] = cand
                        next_reqs.append(_classify_req_for_candidate(instance, state, cand, temperature, max_tokens))
            state["stage"] = "in_progress"

        elif kind == "tso_fix_undef":
            idx = int(req["meta"]["index"])
            ready_fixes.append((idx, raw))

        elif kind == "tso_classify":
            idx = int(req["meta"]["index"])
            cand = state["candidates"][str(idx)]
            parsed = _parse_spec_oracle_json(raw)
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
            state["classifications"][str(idx)] = {
                "index": idx,
                "rc_old": cand["rc_old"],
                "rc_new": cand["rc_new"],
                "parse_error": parse_err,
                "answers": ans,
                "flagged_spec_violation": is_bug,
                "thoughts": str(parsed.get("thoughts", ""))[:1500],
            }

    if ready_fixes:
        with DockerContainer(instance.image, workdir=instance.workdir) as c_base, open_patched_container(instance) as c_buggy:
            for idx, raw in ready_fixes:
                meta = state["pending_fix_meta"].pop(str(idx))
                code = meta["code"]
                fix_obj = UndefinedRefsFixingPrompt(code, meta["undef"])
                fixed_code = fix_obj.parse_answer(raw)
                if fixed_code.strip():
                    code = fixed_code
                    state["n_fixed_undef"] = int(state.get("n_fixed_undef", 0)) + 1
                    state["examples_raw"][str(idx)] = code
                ex_file = method_dir / f"example_{idx:02d}.py"
                ex_file.write_text(code, encoding="utf-8")
                c_base.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                c_buggy.cp_to(ex_file, f"/tmp/tso_ex_{idx:02d}.py")
                rc_old, out_old = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                rc_new, out_new = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)

                skip_reason = _is_test_setup_crash(rc_new, out_new, state["pkg_dir"])
                if skip_reason:
                    state["skipped_setup"].append({"index": idx, "reason": skip_reason})
                    continue

                rc_old2, out_old2 = _exec_python_example(c_base, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                rc_new2, out_new2 = _exec_python_example(c_buggy, f"/tmp/tso_ex_{idx:02d}.py", exec_timeout)
                if (
                    _normalize_runtime_output(rc_old, out_old) != _normalize_runtime_output(rc_old2, out_old2)
                    or _normalize_runtime_output(rc_new, out_new) != _normalize_runtime_output(rc_new2, out_new2)
                ):
                    state["skipped_setup"].append({"index": idx, "reason": "non_deterministic"})
                    continue

                cand = {
                    "index": idx,
                    "rc_old": rc_old,
                    "rc_new": rc_new,
                    "raw_out_new": out_new,
                    "old_output": f"[rc={rc_old}]\n{out_old[:3000]}",
                    "new_output": f"[rc={rc_new}]\n{out_new[:3000]}",
                    "code": code,
                }
                state["candidates"][str(idx)] = cand
                next_reqs.append(_classify_req_for_candidate(instance, state, cand, temperature, max_tokens))

    state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
    state["pending_requests"] = next_reqs
    if not next_reqs and state["stage"] != "await_gen":
        _finalize_testora(instance, state, cfg, out_dir, pricing)
    _save_state(sp, state)
    return state["pending_requests"]


def _advance_llm_acts(
    instance: TaskInstance,
    cfg: dict[str, Any],
    out_dir: Path,
    responses: dict[str, dict[str, Any]],
    max_tokens: int,
    pricing: tuple[float, float, float],
) -> list[dict[str, Any]]:
    sp = _state_path(out_dir, instance.id, "llm_acts")
    state = json.loads(sp.read_text(encoding="utf-8"))
    if state["stage"] == "done":
        return []

    t0 = time.time()
    method_dir = out_dir / "runs" / instance.id / "llm_acts"
    raw_max_rows = cfg.get("max_covering_array_rows")
    max_rows = int(raw_max_rows) if raw_max_rows is not None else None
    max_repairs = int(cfg.get("max_repair_rounds", 2))
    pytest_timeout = int(cfg.get("pytest_timeout_s", 120))

    assert len(state["pending_requests"]) == 1
    req = state["pending_requests"][0]
    resp = responses.get(req["request_id"])
    if resp is None or resp.get("error") is not None or not str(resp.get("content") or "").strip():
        return [req]

    _add_response_usage(state, resp)
    raw = str(resp["content"])
    kind = req["kind"]

    if kind == "acts_ipm":
        _require_vendor_path(
            ACTS_JAR,
            "Place NIST ACTS 3.2 JAR at vendor/baselines/acts/acts_3.2.jar.",
        )
        ipm_try = int(req["meta"].get("ipm_try", 0))
        ipm_text = strip_code_fences(raw, lang="ini")
        model_path = method_dir / "model.txt"
        csv_path = method_dir / "covering_array.csv"
        model_path.write_text(ipm_text + "\n", encoding="utf-8")
        csv_path.unlink(missing_ok=True)
        try:
            ra = subprocess.run(
                ["java", "-Ddoi=2", "-Dalgo=ipog", "-Doutput=csv", "-jar", str(ACTS_JAR), str(model_path), str(csv_path)],
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=60,
            )
            acts_out = ra.stdout + "\n" + ra.stderr
            acts_rc = ra.returncode
        except subprocess.TimeoutExpired:
            acts_out = "[TIMEOUT: NIST ACTS java subprocess exceeded 60s]"
            acts_rc = -1
        (method_dir / "acts_stdout.txt").write_text(acts_out, encoding="utf-8")

        if acts_rc == 0 and csv_path.is_file() and csv_path.read_text(encoding="utf-8").strip():
            ca_rows = [l for l in csv_path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
            ca_subset = "\n".join(ca_rows if (max_rows is None or max_rows <= 0) else ca_rows[: max_rows + 1])
            state["ca_rows_count"] = max(0, len(ca_rows) - 1)
            combined_source_ctx = f"{state['source_ctx'][:5000]}\n\n=== Patch Diff ===\n{state['diff_excerpt'][:4000]}"
            gen_prompt = _ACTS_GROUNDED_TEST_PROMPT.format(
                instruction=state["spec_text"],
                source_ctx=combined_source_ctx,
                test_ctx=state["test_ctx"][:7000],
                csv_text=ca_subset,
            )
            state["stage"] = "await_gen"
            state["pending_requests"] = [
                _make_req(
                    request_id=f"{instance.id}__acts__gen",
                    instance=instance,
                    method="llm_acts",
                    kind="acts_gen",
                    prompt=gen_prompt,
                    temperature=0.0,
                    max_tokens=max_tokens,
                )
            ]
        elif ipm_try == 0:
            acts_err = acts_out.strip()
            retry_prompt = (
                _ACTS_MODEL_PROMPT.format(instruction=state["spec_text"], patch_diff=state["diff_excerpt"])
                + f"\n\nPrevious ACTS parse error (fix syntax strictly):\n{acts_err[:800]}"
            )
            state["ipm_try"] = 1
            state["pending_requests"] = [
                _make_req(
                    request_id=f"{instance.id}__acts__ipm_1",
                    instance=instance,
                    method="llm_acts",
                    kind="acts_ipm",
                    prompt=retry_prompt,
                    temperature=0.0,
                    max_tokens=max_tokens,
                    meta={"ipm_try": 1},
                )
            ]
        else:
            state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
            usage = _usage_from_dict(state["usage"])
            res = MethodResult(
                id=instance.id,
                benchmark=instance.benchmark,
                model=instance.model,
                slug=instance.slug,
                language=instance.language,
                method="llm_acts",
                status="ok",
                duration_s=float(state.get("llm_duration_s", 0.0)) + float(state.get("local_duration_s", 0.0)),
                token_usage=usage,
                cost_usd=_compute_cost_usd(usage, pricing),
                reason=f"acts_parse_failed: {acts_out.strip()[:200]}",
                details={"acts_ok": False},
            )
            _write_result_json(out_dir, instance, "llm_acts", res)
            state["stage"] = "done"
            state["pending_requests"] = []

        state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
        _save_state(sp, state)
        return state["pending_requests"]

    # kind in ("acts_gen", "acts_repair")
    candidate_code = strip_code_fences(raw, lang="python")
    if candidate_code.strip():
        state["current_test_code"] = candidate_code
    test_code = state["current_test_code"]
    test_file = method_dir / "test_llm_acts.py"
    test_file.write_text(test_code + "\n", encoding="utf-8")

    round_idx = int(state.get("repair_round", 0))
    status = "ok"
    reason = ""
    with open_patched_container(instance) as c:
        c.cp_to(test_file, "/tmp/test_llm_acts.py")
        rp_stdout, parsed = run_generated_pytest(
            c, ["/tmp/test_llm_acts.py"], timeout_s=pytest_timeout, pythonpath=instance.workdir
        )

    rp_rc = parsed.returncode
    if parsed.issue == "timeout":
        status = "timeout"
        reason = f"pytest round {round_idx} exceeded {pytest_timeout}s"
        should_finish = True
    else:
        has_setup_err = parsed.errors > 0 or rp_rc in (2, 3, 4)
        state["repair_history"].append({
            "round": round_idx,
            "rc": rp_rc,
            "pytest_counts": parsed.to_dict(),
            "has_setup_error": has_setup_err,
        })
        should_finish = rp_rc == 0 or not has_setup_err or round_idx >= max_repairs

    if should_finish:
        (method_dir / "pytest_on_buggy.txt").write_text(rp_stdout, encoding="utf-8")
        (method_dir / "repair_history.json").write_text(
            json.dumps(state["repair_history"], indent=2) + "\n", encoding="utf-8"
        )
        gold_eval = evaluate_pytest_on_gold(instance, test_file, parsed)
        state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
        usage = _usage_from_dict(state["usage"])
        res = MethodResult(
            id=instance.id,
            benchmark=instance.benchmark,
            model=instance.model,
            slug=instance.slug,
            language=instance.language,
            method="llm_acts",
            status=status,
            duration_s=float(state.get("llm_duration_s", 0.0)) + float(state.get("local_duration_s", 0.0)),
            token_usage=usage,
            cost_usd=_compute_cost_usd(usage, pricing),
            buggy_signal_count=len(parsed.failed_tests),
            buggy_passed_count=parsed.passed,
            generated_artifact_bytes=test_file.stat().st_size if test_file.is_file() else 0,
            gold_eval=gold_eval,
            reason=reason,
            details={
                "acts_ok": True,
                "covering_array_rows": int(state["ca_rows_count"]),
                "repair_rounds": max(0, len(state["repair_history"]) - 1),
                "pytest_counts": parsed.to_dict(),
            },
        )
        _write_result_json(out_dir, instance, "llm_acts", res)
        state["stage"] = "done"
        state["pending_requests"] = []
    else:
        next_round = round_idx + 1
        state["repair_round"] = next_round
        state["stage"] = f"await_repair_{next_round}"
        repair_prompt = _ACTS_REPAIR_PROMPT.format(
            test_code=test_code,
            pytest_out=rp_stdout[-6000:],
            test_ctx=state["test_ctx"][:5000],
        )
        state["pending_requests"] = [
            _make_req(
                request_id=f"{instance.id}__acts__repair_{next_round}",
                instance=instance,
                method="llm_acts",
                kind="acts_repair",
                prompt=repair_prompt,
                temperature=0.0,
                max_tokens=max_tokens,
                meta={"repair_round": next_round},
            )
        ]

    state["local_duration_s"] = round(float(state.get("local_duration_s", 0.0)) + (time.time() - t0), 2)
    _save_state(sp, state)
    return state["pending_requests"]


def _write_batch_requests(
    out_dir: Path,
    round_num: int,
    reqs: list[dict[str, Any]],
    *,
    default_model: str = "glm-5.3-flash",
) -> tuple[Path, Path]:
    """Write both flat `requests.jsonl` and `remote_runner`-native `requests.jsonl.gz` + `manifest.json`."""
    rdir = out_dir / "batches" / f"round_{round_num}"
    rdir.mkdir(parents=True, exist_ok=True)
    reqs_sorted = sorted(reqs, key=lambda r: r["request_id"])

    flat_path = rdir / "requests.jsonl"
    flat_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in reqs_sorted) + ("\n" if reqs_sorted else ""),
        encoding="utf-8",
    )

    gz_path = rdir / "requests.jsonl.gz"
    tmp_gz = rdir / "requests.jsonl.gz.tmp"
    with gzip.open(tmp_gz, "wt", encoding="utf-8", compresslevel=6) as fh:
        for r in reqs_sorted:
            payload: dict[str, Any] = {
                "model": default_model,
                "temperature": float(r.get("temperature", 0.0)),
                "stream": False,
                "messages": r["messages"],
            }
            if r.get("max_tokens"):
                payload["max_tokens"] = int(r["max_tokens"])
            job = {
                "job_id": r["request_id"],
                "request_sha256": _payload_sha256(payload),
                "meta": {
                    "instance_id": r["instance_id"],
                    "benchmark": r["benchmark"],
                    "model": r["model"],
                    "slug": r["slug"],
                    "method": r["method"],
                    "kind": r["kind"],
                    "prompt_chars": sum(len(str(m.get("content") or "")) for m in r["messages"]),
                    **(r.get("meta") or {}),
                },
                "payload": payload,
            }
            fh.write(json.dumps(job, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp_gz.replace(gz_path)

    by_bm = Counter(r["benchmark"] for r in reqs_sorted)
    by_mk = {f"{r_m}:{r_k}": cnt for (r_m, r_k), cnt in sorted(Counter((r["method"], r["kind"]) for r in reqs_sorted).items())}
    manifest_meta = {
        "stage": f"glm53_baselines_acts_testora_r{round_num}",
        "round": round_num,
        "default_model": default_model,
        "total_jobs": len(reqs_sorted),
        "by_benchmark": dict(sorted(by_bm.items())),
        "by_method_kind": by_mk,
        "requests_bytes": gz_path.stat().st_size,
    }
    (rdir / "manifest.json").write_text(json.dumps(manifest_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return flat_path, gz_path


def _copy_intranet_bundle_helpers(out_dir: Path) -> None:
    batches_dir = out_dir / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "scripts/intranet_batch_infer.py", batches_dir / "intranet_batch_infer.py")
    readme = """# Air-Gapped Intranet Inference Bundle (`testora_spec_oracle` + `llm_acts`)

## 1. Run inside the intranet server (Python 3.8+, zero external packages required)

```bash
python3 intranet_batch_infer.py \\
  --requests round_1/requests.jsonl \\
  --responses round_1/responses.jsonl \\
  --base-url http://<INTRANET_HOST>:<PORT>/v1 \\
  --api-key <API_KEY_OR_EMPTY> \\
  --model <SERVED_GLM_MODEL_NAME> \\
  --concurrency 16
```

Notes:
- The script is **100% resumable**: if interrupted or some requests fail, re-run the exact same command and it will only retry missing/failed `request_id`s.
- Use `--no-stream` if your gateway does not support SSE streaming.
- Use `--max-tokens 16384` (or `0` to omit `max_tokens`) if your server enforces a smaller cap than `32768`.
- Use `--extra-body '{"enable_thinking": true}'` if your server requires extra vendor parameters.

## 2. Transfer `round_<k>/responses.jsonl` back to the local Docker machine

Run on the local machine:
```bash
.venv/bin/python scripts/offline_baseline_bridge.py step \\
  --out-dir <OUT_DIR> \\
  --round 1 \\
  --responses <OUT_DIR>/batches/round_1/responses.jsonl \\
  --docker-workers 8
```

This runs local Docker tests + NIST ACTS, writes finalized `result.json` + `results.jsonl`, and emits `batches/round_2/requests.jsonl` (repeat until 0 pending requests remain, typically 3–4 rounds total).
"""
    (batches_dir / "README_INTRANET.md").write_text(readme, encoding="utf-8")


def cmd_prepare(args: argparse.Namespace) -> int:
    manifest = load_manifest(args.manifest)
    methods_cfg = load_methods_config(args.methods_config)
    methods = [m for m in args.methods if m in SUPPORTED_METHODS]
    if not methods:
        raise SystemExit(f"No supported methods selected (choose from {SUPPORTED_METHODS})")

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    # Persist exact manifest & bridge config inside out_dir for self-contained `step` runs
    if args.manifest.resolve() != (out_dir / "manifest.jsonl").resolve():
        shutil.copy2(args.manifest, out_dir / "manifest.jsonl")
    meta = {
        "methods": methods,
        "methods_config": str(args.methods_config),
        "default_model": args.default_model,
        "max_tokens": args.max_tokens,
        "pricing": [args.pricing_input, args.pricing_cached, args.pricing_output],
    }
    (out_dir / "bridge_config.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

    round1_reqs: list[dict[str, Any]] = []

    if "testora_spec_oracle" in methods:
        cfg_tso = methods_cfg["testora_spec_oracle"]
        for inst in manifest:
            req = _prepare_testora(inst, cfg_tso, out_dir, args.max_tokens)
            if req:
                round1_reqs.append(req)
        print(f"[prepare] testora_spec_oracle ready: {sum(1 for r in round1_reqs if r['method'] == 'testora_spec_oracle')} requests", flush=True)

    if "llm_acts" in methods:
        cfg_acts = methods_cfg["llm_acts"]
        t0 = time.time()
        done_acts = 0
        with ThreadPoolExecutor(max_workers=max(1, args.docker_workers)) as pool:
            futs = {
                pool.submit(_prepare_llm_acts, inst, cfg_acts, out_dir, args.max_tokens): inst.id
                for inst in manifest
            }
            for fut in as_completed(futs):
                req = fut.result()
                done_acts += 1
                if req:
                    round1_reqs.append(req)
                if done_acts % 15 == 0 or done_acts == len(manifest):
                    print(
                        f"  [prepare llm_acts Docker ctx] {done_acts}/{len(manifest)} ({time.time() - t0:.1f}s)",
                        flush=True,
                    )

    req_path, gz_path = _write_batch_requests(out_dir, 1, round1_reqs, default_model=args.default_model)
    _copy_intranet_bundle_helpers(out_dir)

    by_mk = Counter((r["benchmark"], r["method"], r["kind"]) for r in round1_reqs)
    print(
        f"\n[prepare] Exported Round 1 -> {gz_path} (total={len(round1_reqs)} jobs, "
        f"gz={gz_path.stat().st_size:,} B, raw={req_path.stat().st_size:,} B)"
    )
    for k, v in sorted(by_mk.items()):
        print(f"  {k}: {v}")
    return 0


def cmd_step(args: argparse.Namespace) -> int:
    out_dir: Path = args.out_dir
    bridge_cfg = json.loads((out_dir / "bridge_config.json").read_text(encoding="utf-8"))
    manifest = load_manifest(out_dir / "manifest.jsonl")
    methods = list(bridge_cfg["methods"])
    methods_cfg = load_methods_config(Path(args.methods_config or bridge_cfg["methods_config"]))
    max_tokens = int(args.max_tokens if args.max_tokens is not None else bridge_cfg["max_tokens"])
    pricing = tuple(float(x) for x in bridge_cfg["pricing"])

    responses = _load_responses(args.responses)
    ok_resps = sum(1 for r in responses.values() if r.get("error") is None and str(r.get("content") or "").strip())
    err_resps = len(responses) - ok_resps
    print(f"[step round={args.round}] Loaded {len(responses)} responses (ok={ok_resps}, err={err_resps})", flush=True)

    next_reqs: list[dict[str, Any]] = []
    t0 = time.time()

    def _run_pair(inst: TaskInstance, method: str) -> list[dict[str, Any]]:
        if method == "testora_spec_oracle":
            return _advance_testora(inst, methods_cfg["testora_spec_oracle"], out_dir, responses, max_tokens, pricing)
        if method == "llm_acts":
            return _advance_llm_acts(inst, methods_cfg["llm_acts"], out_dir, responses, max_tokens, pricing)
        raise ValueError(f"Unsupported method: {method}")

    jobs = [(inst, m) for inst in manifest for m in methods]
    with ThreadPoolExecutor(max_workers=max(1, args.docker_workers)) as pool:
        futs = {pool.submit(_run_pair, inst, m): (inst.id, m) for inst, m in jobs}
        for idx, fut in enumerate(as_completed(futs), 1):
            reqs = fut.result()
            next_reqs.extend(reqs)
            if idx % 20 == 0 or idx == len(jobs):
                print(
                    f"  [step round={args.round}] advanced {idx}/{len(jobs)} pairs ({time.time() - t0:.1f}s)",
                    flush=True,
                )

    done_count = _refresh_results_jsonl(out_dir, manifest, methods)
    print(f"\n[step round={args.round}] Finalized {done_count}/{len(jobs)} pairs -> {out_dir / 'results.jsonl'}")

    if next_reqs:
        next_round = args.round + 1
        req_path, gz_path = _write_batch_requests(
            out_dir,
            next_round,
            next_reqs,
            default_model=bridge_cfg.get("default_model", "glm-5.3-flash"),
        )
        by_mk = Counter((r["benchmark"], r["method"], r["kind"]) for r in next_reqs)
        print(
            f"[step round={args.round}] Exported Round {next_round} -> {gz_path} "
            f"(total={len(next_reqs)} jobs, gz={gz_path.stat().st_size:,} B, raw={req_path.stat().st_size:,} B)"
        )
        for k, v in sorted(by_mk.items()):
            print(f"  {k}: {v}")
    else:
        print(f"[step round={args.round}] ALL DONE! 0 pending requests remain.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline file-transfer bridge for Testora-SpecOracle & LLM+ACTS.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prepare", help="Prepare Docker contexts and export Round 1 requests.jsonl")
    p_prep.add_argument("--manifest", required=True, type=Path)
    p_prep.add_argument("--out-dir", required=True, type=Path)
    p_prep.add_argument("--methods-config", type=Path, default=REPO_ROOT / "eval_harness/configs/methods_notrunc.yaml")
    p_prep.add_argument("--methods", nargs="+", default=list(SUPPORTED_METHODS))
    p_prep.add_argument("--docker-workers", type=int, default=8)
    p_prep.add_argument("--default-model", default="glm-5.3-flash")
    p_prep.add_argument("--max-tokens", type=int, default=32768)
    p_prep.add_argument("--pricing-input", type=float, default=0.075)
    p_prep.add_argument("--pricing-cached", type=float, default=0.015)
    p_prep.add_argument("--pricing-output", type=float, default=0.25)

    p_step = sub.add_parser("step", help="Ingest Round k responses.jsonl, run Docker/ACTS, emit Round k+1 requests.jsonl")
    p_step.add_argument("--out-dir", required=True, type=Path)
    p_step.add_argument("--round", required=True, type=int)
    p_step.add_argument("--responses", required=True, type=Path)
    p_step.add_argument("--methods-config", type=Path, default=None)
    p_step.add_argument("--docker-workers", type=int, default=8)
    p_step.add_argument("--max-tokens", type=int, default=None)

    args = parser.parse_args()
    if args.cmd == "prepare":
        return cmd_prepare(args)
    return cmd_step(args)


if __name__ == "__main__":
    sys.exit(main())
