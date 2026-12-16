"""EviWeave end-to-end method adapter for eval_harness.

Invokes the standalone `eviweave` algorithm package (`collect` -> `combinations`)
via subprocess without modifying `src/eviweave/`, renders the selected Top-k A+B
evidence pairs (plus source & consumer contexts) into a specification-grounded
combinatorial test prompt, runs up to `max_repair_rounds` setup-error repairs,
and evaluates sound Fail-to-Pass on `c_gold`.
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

from eval_harness.docker_env import (
    DockerContainer,
    evaluate_pytest_on_gold,
    open_patched_container,
    run_generated_pytest,
    resolve_image_head_commit,
)
from eval_harness.llm_client import LLMClient
from eval_harness.methods.baselines import strip_code_fences
from eval_harness.pytest_evidence import PytestRun
from eval_harness.schema import (
    ChannelSpec,
    MethodResult,
    ModelSpec,
    TaskInstance,
    TokenUsage,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"

_SUBMIT_MARKER = "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"

_EXT_TO_LANG = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
}

_EVIWEAVE_TEST_GEN_PROMPT = """You are an expert software testing engineer writing combinatorial tests from EviWeave's recovered A+B evidence pairs.

Each evidence pair below connects:
- **Baseline validation A**: an actual test/script the agent wrote or executed during development (already demonstrating real imports, fixtures, and call skeletons).
- **Supporting evidence B**: peer test conditions or cross-API source conditions that attach to A's call/result to exercise untested combinations.

## Task Specification (Ground Truth Oracle)
{specification}

## EviWeave Top-{top_k} A+B Evidence Pairs
{evidence_text}

## Requirements
1. Write a standalone `pytest` file testing the untested option/mode/error combinations revealed by these A+B pairs.
2. Reuse the real imports, fixtures, and call skeletons from baseline A, splicing in the new conditions from B.
3. Ground EVERY assertion strictly in the **Task Specification** (NOT the buggy patch's behavior).
4. Keep every test function as a top-level `def test_...():` function.
5. Output ONLY valid Python code inside a single ```python ... ``` block.
"""

_EVIWEAVE_REPAIR_PROMPT = """The generated EviWeave combinatorial pytest file hit test-side setup/syntax/import/API errors.

## Current Test File
```python
{test_code}
```

## Pytest Output
```
{pytest_out}
```

## Rules
1. Fix ONLY test-side syntax, import, fixture, or API usage errors.
2. NEVER weaken or remove specification-based `AssertionError` assertions!
3. Output ONLY the complete corrected Python file inside a single ```python ... ``` block.
"""


def _lang_for_path(path_str: str) -> str:
    return _EXT_TO_LANG.get(Path(path_str).suffix.lower(), "text")


def _inject_base_commit_in_toml(toml_text: str, sha: str) -> str:
    """Insert `base_commit_hash = "<sha>"` under [metadata] when omitted (e.g. RoadmapBench task.toml)."""
    parsed = tomllib.loads(toml_text)
    if parsed.get("metadata", {}).get("base_commit_hash"):
        return toml_text
    if re.search(r"(?m)^\[metadata\]\s*$", toml_text):
        updated = re.sub(
            r"(?m)^(\[metadata\]\s*)$",
            rf'\1\nbase_commit_hash = "{sha}"',
            toml_text,
            count=1,
        )
    else:
        updated = toml_text.rstrip() + f'\n\n[metadata]\nbase_commit_hash = "{sha}"\n'
    check = tomllib.loads(updated)
    if check.get("metadata", {}).get("base_commit_hash") != sha:
        raise RuntimeError("Failed to inject base_commit_hash into staged task.toml")
    return updated


def _normalize_atif_for_replay(doc: dict[str, Any]) -> dict[str, Any]:
    """Attach canonical unexecuted observation when mini-swe-agent ATIF-v1.7 omits observation on terminal submit step."""
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        return doc
    last = steps[-1]
    tcs = last.get("tool_calls") or []
    obs_results = (last.get("observation") or {}).get("results") or []
    if not tcs or len(obs_results) >= len(tcs):
        return doc
    if not any(_SUBMIT_MARKER in json.dumps(tc.get("arguments") or "") for tc in tcs):
        return doc

    out_doc = dict(doc)
    out_steps = list(steps)
    patched_last = dict(last)
    unexec_payload = json.dumps({"returncode": -1, "output": "", "exception_info": "action was not executed"})
    new_results = list(obs_results)
    for tc in tcs[len(obs_results):]:
        entry: dict[str, Any] = {"content": unexec_payload}
        if tc.get("tool_call_id"):
            entry["tool_call_id"] = tc["tool_call_id"]
        new_results.append(entry)
    patched_last["observation"] = {"results": new_results}
    out_steps[-1] = patched_last
    out_doc["steps"] = out_steps
    return out_doc


def _stage_collect_input(instance: TaskInstance, input_dir: Path) -> None:
    """Stage the four canonical inputs expected by `eviweave.replay` without mutating raw benchmark files."""
    input_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(instance.instruction_path, input_dir / "instruction.md")
    shutil.copy2(instance.patch_path, input_dir / "model.patch")

    # Stage task.toml, injecting resolved base_commit_hash when benchmark omits it (RoadmapBench).
    toml_text = (instance.task_dir / "task.toml").read_text(encoding="utf-8")
    if not tomllib.loads(toml_text).get("metadata", {}).get("base_commit_hash"):
        sha = resolve_image_head_commit(instance.image)
        toml_text = _inject_base_commit_in_toml(toml_text, sha)
    (input_dir / "task.toml").write_text(toml_text, encoding="utf-8")

    # Stage trajectory.json, normalizing ATIF-v1.7 unexecuted terminal submission steps.
    traj_doc = json.loads(instance.trajectory_path.read_text(encoding="utf-8"))
    traj_norm = _normalize_atif_for_replay(traj_doc)
    (input_dir / "trajectory.json").write_text(json.dumps(traj_norm, ensure_ascii=False), encoding="utf-8")


def _collect_validated(replay_dir: Path, manifest_path: Path) -> bool:
    """Verify Stage-1 replay both produced manifest.json AND passed submission state validation."""
    summary_path = replay_dir / "summary.json"
    if not (manifest_path.is_file() and summary_path.is_file()):
        return False
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    return bool(summary.get("state_validation_passed"))


def _prune_checkpoint_image(replay_dir: Path) -> None:
    ckpt_path = replay_dir / "checkpoint.json"
    if not ckpt_path.is_file():
        return
    image_id = json.loads(ckpt_path.read_text(encoding="utf-8")).get("image_id")
    if image_id:
        subprocess.run(["docker", "rmi", "-f", str(image_id)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)


def _format_eviweave_evidence(comb_dir: Path, top_k: int, *, total_char_budget: int = 28000) -> tuple[str, int]:
    """Read choices.json + packages.json.gz + source_parts.json.gz + consumer_source_contexts.json.gz with balanced fences."""
    choices: list[dict[str, Any]] = json.loads((comb_dir / "choices.json").read_text(encoding="utf-8"))
    with gzip.open(comb_dir / "packages.json.gz", "rt", encoding="utf-8") as gz:
        packages: dict[str, list[dict[str, Any]]] = json.load(gz)
    with gzip.open(comb_dir / "source_parts.json.gz", "rt", encoding="utf-8") as gz:
        source_parts: dict[str, dict[str, Any]] = json.load(gz)
    relations: dict[str, list[dict[str, Any]]] = {}
    rel_path = comb_dir / "match_relations.json.gz"
    if rel_path.is_file():
        with gzip.open(rel_path, "rt", encoding="utf-8") as gz:
            relations = json.load(gz)
    consumer_ctxs: dict[str, dict[str, Any]] = {}
    ctx_path = comb_dir / "consumer_source_contexts.json.gz"
    if ctx_path.is_file():
        with gzip.open(ctx_path, "rt", encoding="utf-8") as gz:
            consumer_ctxs = json.load(gz)

    selected = choices[:top_k]
    if not selected:
        return "", 0

    per_pair_budget = max(1400, total_char_budget // len(selected))
    mat_cap = max(500, int(per_pair_budget * 0.36))
    src_cap = max(300, int(per_pair_budget * 0.16))

    blocks: list[str] = []
    for idx, ch in enumerate(selected, 1):
        ident = ch["complete_identity"]
        origin = ch.get("origin", "pair")
        lines = [f"### Pair #{idx} (rank={ch.get('rank', idx)}, origin={origin})"]
        pair_mats = packages.get(ident) or []
        for label, mat in zip(("A (Baseline Validation)", "B (Supporting Evidence)"), pair_mats):
            mat_path = mat.get("path", "<unknown>")
            mat_name = mat.get("name", "<program>")
            mat_kind = mat.get("kind", "unknown")
            mat_lang = _lang_for_path(mat_path)
            mat_text = (mat.get("text") or "").strip()[:mat_cap]
            lines.append(f"[{label}] {mat_path}::{mat_name} ({mat_kind})\n```{mat_lang}\n{mat_text}\n```")

            part_chunks: list[str] = []
            for part in (mat.get("parts") or [])[:3]:
                sp = source_parts.get(part.get("source", ""))
                if not sp:
                    continue
                ex_text = "\n".join(e.get("text", "") for e in (sp.get("excerpts") or []))
                if ex_text.strip():
                    part_chunks.append(f"# {sp.get('path', '')}\n{ex_text[:src_cap]}")
            if part_chunks:
                joined_parts = "\n\n".join(part_chunks)[:src_cap]
                lines.append(f"[Source Excerpts]\n```{mat_lang}\n{joined_parts}\n```")

        ctx_row = consumer_ctxs.get(ident)
        if ctx_row:
            ctx_chunks: list[str] = []
            for part in (ctx_row.get("parts") or [])[:3]:
                sp = source_parts.get(part.get("source", ""))
                if not sp:
                    continue
                ex_text = "\n".join(e.get("text", "") for e in (sp.get("excerpts") or []))
                if ex_text.strip():
                    ctx_chunks.append(f"# {sp.get('path', '')}\n{ex_text[:src_cap]}")
            if ctx_chunks:
                lines.append(f"[Consumer Context]\n```text\n{'\n\n'.join(ctx_chunks)[:src_cap]}\n```")

        rel_rows = relations.get(ident) or []
        if rel_rows:
            rel_brief = json.dumps(rel_rows[0].get("relation", {}), ensure_ascii=False)[:400]
            lines.append(f"[Relation Hint] {rel_brief}")
        blocks.append("\n".join(lines))

    # Assemble whole pairs within total_char_budget so code fences are NEVER split mid-block.
    kept_blocks: list[str] = []
    used = 0
    for blk in blocks:
        sep = 2 if kept_blocks else 0
        if kept_blocks and used + sep + len(blk) > total_char_budget:
            break
        kept_blocks.append(blk)
        used += sep + len(blk)
    return "\n\n".join(kept_blocks), len(kept_blocks)


def run_eviweave(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    if instance.language not in cfg["languages"]:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="eviweave",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason=f"language={instance.language} not in {cfg['languages']}",
        )
    if instance.workspace_tar_path is not None and not (instance.task_dir / "task.toml").is_file():
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="eviweave",
            status="env_incompatible", duration_s=0.0, token_usage=TokenUsage(), cost_usd=0.0,
            reason="eviweave Stage-1 replay requires git task.toml + model.patch (0-to-1 workspace replay not yet supported)",
        )

    t0 = time.time()
    top_k = int(cfg.get("top_k_pairs", 10))
    action_timeout = float(cfg.get("action_timeout_s", 120.0))
    max_repairs = int(cfg.get("max_repair_rounds", 2))
    pytest_timeout = int(cfg.get("pytest_timeout_s", 120))
    prune_ckpt = bool(cfg.get("prune_checkpoint_image", True))

    input_dir = out_dir / "collect_input"
    replay_dir = out_dir / "replay"
    manifest_path = replay_dir / "tests" / "manifest.json"
    comb_dir = out_dir / "combinations"

    sub_env = dict(os.environ)
    sub_env["PYTHONPATH"] = f"{SRC_DIR}:{sub_env.get('PYTHONPATH', '')}".rstrip(":")

    # Stage 1: EviWeave trajectory replay & collection (zero LLM calls)
    t_ev0 = time.time()
    if not _collect_validated(replay_dir, manifest_path):
        _stage_collect_input(instance, input_dir)
        if replay_dir.exists():
            shutil.rmtree(replay_dir)
        try:
            rc_col = subprocess.run(
                [
                    sys.executable, "-B", "-m", "eviweave", "collect",
                    "--case-id", instance.slug,
                    "--input-directory", str(input_dir),
                    "--out", str(replay_dir),
                    "--action-timeout", str(action_timeout),
                ],
                env=sub_env, text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800,
            )
        except subprocess.TimeoutExpired as te:
            out_txt = (te.stdout or "") if isinstance(te.stdout, str) else (te.stdout or b"").decode("utf-8", "replace")
            (out_dir / "collect_stdout.txt").write_text(out_txt, encoding="utf-8")
            return MethodResult(
                id=instance.id, benchmark=instance.benchmark, model=instance.model,
                slug=instance.slug, language=instance.language, method="eviweave",
                status="timeout", duration_s=time.time() - t0, token_usage=TokenUsage(), cost_usd=0.0,
                reason="eviweave collect exceeded 1800s",
            )
        (out_dir / "collect_stdout.txt").write_text(rc_col.stdout, encoding="utf-8")
        if rc_col.returncode == 2:
            if prune_ckpt:
                _prune_checkpoint_image(replay_dir)
            return MethodResult(
                id=instance.id, benchmark=instance.benchmark, model=instance.model,
                slug=instance.slug, language=instance.language, method="eviweave",
                status="ok", duration_s=time.time() - t0, token_usage=TokenUsage(), cost_usd=0.0,
                reason="eviweave_collect_state_mismatch",
                details={"collect_rc": 2},
            )
        if rc_col.returncode != 0 or not _collect_validated(replay_dir, manifest_path):
            raise RuntimeError(
                f"eviweave collect crashed on {instance.id} (rc={rc_col.returncode}):\n{rc_col.stdout[-1500:]}"
            )

    # Stage 2: EviWeave Top-k A+B evidence selection (zero LLM calls)
    if not (comb_dir / "choices.json").is_file():
        if comb_dir.exists():
            shutil.rmtree(comb_dir)
        try:
            rc_comb = subprocess.run(
                [
                    sys.executable, "-B", "-m", "eviweave", "combinations",
                    "--manifest", str(manifest_path),
                    "--out", str(comb_dir),
                ],
                env=sub_env, text=True, encoding="utf-8", errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600,
            )
        except subprocess.TimeoutExpired as te:
            out_txt = (te.stdout or "") if isinstance(te.stdout, str) else (te.stdout or b"").decode("utf-8", "replace")
            (out_dir / "combinations_stdout.txt").write_text(out_txt, encoding="utf-8")
            return MethodResult(
                id=instance.id, benchmark=instance.benchmark, model=instance.model,
                slug=instance.slug, language=instance.language, method="eviweave",
                status="timeout", duration_s=time.time() - t0, token_usage=TokenUsage(), cost_usd=0.0,
                reason="eviweave combinations exceeded 600s",
            )
        (out_dir / "combinations_stdout.txt").write_text(rc_comb.stdout, encoding="utf-8")
        if rc_comb.returncode != 0 or not (comb_dir / "choices.json").is_file():
            raise RuntimeError(
                f"eviweave combinations crashed on {instance.id} (rc={rc_comb.returncode}):\n{rc_comb.stdout[-1500:]}"
            )
    if prune_ckpt:
        _prune_checkpoint_image(replay_dir)
    evidence_duration_s = round(time.time() - t_ev0, 2)

    evidence_text, n_selected = _format_eviweave_evidence(comb_dir, top_k=top_k)
    if n_selected == 0:
        return MethodResult(
            id=instance.id, benchmark=instance.benchmark, model=instance.model,
            slug=instance.slug, language=instance.language, method="eviweave",
            status="ok", duration_s=time.time() - t0, token_usage=TokenUsage(), cost_usd=0.0,
            reason="zero_selected_pairs",
            details={"evidence_duration_s": evidence_duration_s, "n_selected_pairs": 0},
        )

    # Stage 3: Evidence-grounded combinatorial test generation + <=2 setup repair rounds
    instruction = instance.instruction_path.read_text(encoding="utf-8")
    test_file = out_dir / "test_eviweave_comb.py"
    parsed = PytestRun(issue="not_run")
    repair_history: list[dict[str, Any]] = []
    status = "ok"
    reason = ""

    with LLMClient(model, channel) as llm:
        test_code = strip_code_fences(
            llm.complete(
                _EVIWEAVE_TEST_GEN_PROMPT.format(
                    specification=instruction[:9000],
                    top_k=n_selected,
                    evidence_text=evidence_text,
                ),
                temperature=0.0,
            ),
            lang="python",
        )

        with open_patched_container(instance) as c:
            rp_stdout = ""
            for round_idx in range(max_repairs + 1):
                test_file.write_text(test_code + "\n", encoding="utf-8")
                c.cp_to(test_file, "/tmp/test_eviweave_comb.py")
                rp_stdout, parsed = run_generated_pytest(
                    c, ["/tmp/test_eviweave_comb.py"], timeout_s=pytest_timeout, pythonpath=instance.workdir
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
                        _EVIWEAVE_REPAIR_PROMPT.format(test_code=test_code, pytest_out=rp_stdout[-6000:]),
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
        method="eviweave",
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
            "evidence_duration_s": evidence_duration_s,
            "n_selected_pairs": n_selected,
            "repair_rounds": max(0, len(repair_history) - 1),
            "pytest_counts": parsed.to_dict(),
        },
    )
