"""Shared Docker slot execution, reusable `base_anchor` runner, and paced LLM calls."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.execution import (
    BaseRepoReader,
    CheckpointContainerPool,
    run_in_checkpoint,
)
from eviweave.llm import MODEL
from eviweave.llm import chat_turn as _raw_chat_turn_llm
from eviweave.probe import parse_graft_observations, select_probe_event
from research.v6_host_graft_20261206.evaluation import strip_epoch_ms
from research.v6_host_graft_20261206.p0_regression import has_missing_build_error

_LLM_PACE_LOCK = threading.Lock()
_LLM_LAST_LAUNCH = 0.0
_LLM_MIN_INTERVAL_SEC = 0.05


def _pace_llm() -> None:
    global _LLM_LAST_LAUNCH
    with _LLM_PACE_LOCK:
        now = time.monotonic()
        wait = _LLM_MIN_INTERVAL_SEC - (now - _LLM_LAST_LAUNCH)
        if wait > 0:
            time.sleep(wait)
        _LLM_LAST_LAUNCH = time.monotonic()


def chat_turn_llm(messages, tools, out, *, root, model=None, turn_tag: str = "turn",
                  json_object: bool = False, reasoning_effort=None):
    """Paced experiment-harness wrapper over `eviweave.llm.chat_turn`."""
    _pace_llm()
    return _raw_chat_turn_llm(
        messages, tools, out, root=root, model=model, turn_tag=turn_tag, json_object=json_object,
        reasoning_effort=reasoning_effort,
    )


def recorded_usage(directory: Path):
    """On interrupted model runs count usage from completed turns only."""
    responses = [read_json(p) for p in directory.glob("turn_*_response.json")]
    usage = [r["usage"] for r in responses if r.get("usage")]
    prompt = sum(u["prompt_tokens"] for u in usage)
    completion = sum(u["completion_tokens"] for u in usage)
    return {
        "turns": len(responses),
        "tokens_prompt": prompt,
        "tokens_cached": sum(u.get("prompt_tokens_details", {}).get("cached_tokens", 0) for u in usage),
        "tokens_completion": completion,
        "tokens_total": prompt + completion,
        "usage_incomplete": True,
    }


def run_in_slot(
    slot: dict[str, Any],
    side: str,
    code: str,
    tag_dir: Path,
    pool: CheckpointContainerPool | None,
    *,
    docker_sem: threading.Semaphore | None = None,
) -> dict[str, Any]:
    tag_dir.mkdir(parents=True, exist_ok=True)
    target = slot["files"][0]["destination"]
    probe_file = tag_dir / "probe_run.txt"
    probe_file.write_text(code)

    def _exec() -> dict[str, Any]:
        return run_in_checkpoint(
            slot["checkpoint"],
            slot["command"],
            tag_dir / f"native_{side}",
            workdir=slot["workdir"],
            env=slot["env"],
            timeout=slot["timeout"],
            build_commands=slot["build_commands"],
            files=[(probe_file, target)],
            source_paths=(),
            container_pool=pool,
        )

    try:
        if docker_sem is not None:
            with docker_sem:
                receipt = _exec()
        else:
            receipt = _exec()
    except RuntimeError as exc:
        if "docker exited " not in str(exc):
            raise
        error = {
            "status": "container_error",
            "native_ok": False,
            "returncode": None,
            "source_unchanged": None,
            "arms": {},
            "output_tail": str(exc)[-4000:],
        }
        write_json(tag_dir / f"native_{side}" / "result.json", {
            "status": "container_error", "execution": None, "sources": {"before": {}, "unchanged": None},
            "error": error["output_tail"],
        })
        return error
    return read_slot_result(receipt)


def read_slot_result(receipt):
    """Use the same runner evidence during live execution and frozen regrading."""
    ex = receipt["execution"]
    stdout = Path(ex["output"]).read_text(errors="replace") if ex else ""
    parsed = parse_graft_observations(stdout)
    return {
        "status": receipt["status"],
        "native_ok": bool(ex and ex.get("returncode") == 0),
        "returncode": ex.get("returncode") if ex else None,
        "source_unchanged": receipt["sources"]["unchanged"] if receipt["sources"]["before"] else None,
        "arms": parsed,
        "output": ex["output"] if ex else None,
        "output_tail": stdout[-4000:],
    }


def compute_base_anchor_key(ba_slot: dict[str, Any], code: str) -> str:
    """Bind a `base_anchor` receipt to the exact base checkpoint, effective slot, and wrapped probe code."""
    payload = {
        "execution": "isolated_single_event_v2",
        "checkpoint": ba_slot["checkpoint"],
        "command": ba_slot["command"],
        "workdir": ba_slot["workdir"],
        "destination": ba_slot["files"][0]["destination"],
        "build_commands": list(ba_slot.get("build_commands") or ()),
        "env": dict(ba_slot.get("env") or {}),
        "timeout": ba_slot.get("timeout"),
        "code_sha256": hashlib.sha256(code.encode("utf-8")).hexdigest(),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def load_cached_base_anchor(
    anchor_dir: Path,
    *,
    expected_key: str,
) -> tuple[bool, dict[str, Any] | None, bool]:
    """Load a previously recorded `base_anchor.json` receipt iff its execution identity matches `expected_key`."""
    receipt = anchor_dir / "base_anchor.json"
    if receipt.is_file():
        data = read_json(receipt)
        if data.get("anchor_key") == expected_key:
            return True, data.get("base_ev"), bool(data.get("clean"))
    return False, None, False


def run_base_anchor(
    b_slot: dict[str, Any] | None,
    code: str,
    target_ev: dict[str, Any] | None,
    out_dir: Path,
    pool: CheckpointContainerPool | None,
    *,
    docker_sem: threading.Semaphore | None = None,
    reuse_dir: Path | None = None,
) -> tuple[dict[str, Any] | None, bool | None]:
    """Execute (or identity-verified reuse) a probe once on pre-patch `base_commit` and compare against `target_ev`."""
    if b_slot is None:
        return None, None

    ba_slot = dict(b_slot, timeout=min(int(b_slot.get("timeout") or 45), 45))
    anchor_key = compute_base_anchor_key(ba_slot, code)

    if reuse_dir is not None:
        hit, cached_ev, cached_clean = load_cached_base_anchor(reuse_dir, expected_key=anchor_key)
        if hit:
            out_dir.mkdir(parents=True, exist_ok=True)
            write_json(out_dir / "base_anchor.json", {
                "anchor_key": anchor_key,
                "clean": cached_clean,
                "base_ev": cached_ev,
                "reused_from": str(reuse_dir / "base_anchor.json"),
            })
            eq = typed_equal(strip_epoch_ms(cached_ev), strip_epoch_ms(target_ev)) if cached_ev is not None else None
            return cached_ev, eq

    b_res = run_in_slot(ba_slot, "base", code, out_dir, pool, docker_sem=docker_sem)
    b_ev, b_align, _ = select_probe_event(b_res)
    clean = bool(
        b_align.startswith("ok")
        and not has_missing_build_error(str(b_res.get("output_tail") or ""))
    )
    saved_ev = b_ev if clean else None
    write_json(out_dir / "base_anchor.json", {
        "anchor_key": anchor_key,
        "clean": clean,
        "status": b_res["status"],
        "align_status": b_align,
        "base_ev": saved_ev,
    })
    if saved_ev is None:
        return None, None
    eq = typed_equal(strip_epoch_ms(saved_ev), strip_epoch_ms(target_ev))
    return saved_ev, eq


def make_base_tools(
    base_reader: BaseRepoReader,
    b_slot: dict[str, Any] | None,
) -> tuple[Callable[[str, int, int], str], Callable[[str, str], str]]:
    """Build `(read_base_lines, search_base_repo)` closures pinned strictly to `base_commit`."""
    b_img = str(b_slot["checkpoint"]["image_id"]) if b_slot else None
    b_head = str(b_slot["checkpoint"]["head"]) if b_slot else None

    def _read_base(rel: str, start_line: int, end_line: int) -> str:
        if not b_img or not b_head:
            return "ERROR: no pre-patch base checkpoint available"
        return base_reader.read_lines_at(
            image_id=b_img, head=b_head, rel_path=rel, start_line=start_line, end_line=end_line
        )

    def _search_base(pattern: str, path_prefix: str) -> str:
        if not b_img or not b_head:
            return "ERROR: no pre-patch base checkpoint available"
        return base_reader.search_at(
            image_id=b_img, head=b_head, pattern=pattern, path_prefix=path_prefix
        )

    return _read_base, _search_base


__all__ = [
    "MODEL",
    "chat_turn_llm",
    "compute_base_anchor_key",
    "load_cached_base_anchor",
    "make_base_tools",
    "run_base_anchor",
    "run_in_slot",
]
