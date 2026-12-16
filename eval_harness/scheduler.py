"""Channel-isolated parallel scheduler with O(1) incremental JSONL logging, partial-spend preservation, and clean shutdown."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

from eval_harness.docker_env import GLOBAL_PREPARED_CACHE
from eval_harness.llm_client import InsufficientBalanceError, LLMAPIError
from eval_harness.reporting import refresh_reports_from_runs, write_all_reports
from eval_harness.schema import ChannelSpec, MethodResult, ModelSpec, TaskInstance, TokenUsage

JobFn = Callable[[TaskInstance, str, Path], MethodResult]


def _safe_dir_component(value: str) -> str:
    """Sanitize path separators so instance IDs/model names with '/' remain single path components."""
    return value.replace("/", "__").replace("\\", "__")


class ChannelScheduler:
    """Runs jobs across independent per-channel worker pools to eliminate head-of-line blocking."""

    def __init__(
        self,
        channels: dict[str, ChannelSpec],
        models: dict[str, ModelSpec],
        out_dir: Path,
        *,
        resume: bool = True,
        live_report: bool = False,
        live_report_interval_s: float = 10.0,
        local_workers: int | None = None,
    ) -> None:
        self.channels = channels
        self.models = models
        self.out_dir = out_dir
        self.resume = resume
        self.live_report = live_report
        self.live_report_interval_s = live_report_interval_s
        default_local = min(48, max(24, sum(c.max_concurrency for c in channels.values()) * 2))
        self.local_workers = max(1, local_workers if local_workers is not None else default_local)
        self._write_lock = threading.Lock()
        self._last_report_ts = 0.0
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def _artifact_dir(self, instance: TaskInstance, method: str) -> Path:
        return self.out_dir / "runs" / _safe_dir_component(instance.id) / _safe_dir_component(method)

    def _result_file(self, instance: TaskInstance, method: str) -> Path:
        return self._artifact_dir(instance, method) / "result.json"

    def _load_existing(self, instance: TaskInstance, method: str) -> dict | None:
        p = self._result_file(instance, method)
        if not (self.resume and p.is_file()):
            return None
        row = json.loads(p.read_text(encoding="utf-8"))
        if row.get("status") in ("ok", "timeout", "env_incompatible"):
            return row
        return None

    def _persist_single(self, instance: TaskInstance, method: str, flat: dict) -> None:
        p = self._result_file(instance, method)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(flat, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, p)

    def _write_rows_jsonl(self, rows: list[dict]) -> list[dict]:
        ordered = sorted(rows, key=lambda r: (r["benchmark"], r["model"], r["method"], r["slug"]))
        jsonl_path = self.out_dir / "results.jsonl"
        tmp = jsonl_path.with_suffix(".jsonl.tmp")
        tmp.write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in ordered) + ("\n" if ordered else ""),
            encoding="utf-8",
        )
        os.replace(tmp, jsonl_path)
        return ordered

    def rebuild_results_jsonl(self) -> list[dict]:
        """Collect all per-job result.json files under runs/ into one canonical sorted results.jsonl."""
        rows: list[dict] = []
        runs_dir = self.out_dir / "runs"
        if runs_dir.is_dir():
            for rp in sorted(runs_dir.rglob("result.json")):
                rows.append(json.loads(rp.read_text(encoding="utf-8")))
        return self._write_rows_jsonl(rows)

    def run_all(self, jobs: list[tuple[TaskInstance, str]], fn: JobFn) -> list[dict]:
        rows_by_key: dict[tuple[str, str], dict] = {}
        by_channel: dict[str, list[tuple[TaskInstance, str]]] = defaultdict(list)
        skipped = 0

        for inst, method in jobs:
            existing = self._load_existing(inst, method)
            if existing is not None:
                rows_by_key[(inst.id, method)] = existing
                skipped += 1
                continue
            ch_name = self.models[inst.model].channel
            by_channel[ch_name].append((inst, method))

        # Write initial snapshot (resumed rows only when resume=True; fresh empty file when resume=False)
        self._write_rows_jsonl(list(rows_by_key.values()))
        jsonl_path = self.out_dir / "results.jsonl"

        total_pending = sum(len(v) for v in by_channel.values())
        active_workers = min(self.local_workers, max(1, total_pending))
        print(
            f"[scheduler] total={len(jobs)} | resumed={skipped} | pending={total_pending} | "
            f"local_workers={active_workers} | "
            f"api_channels={ {k: f'{len(v)} jobs @ {self.channels[k].max_concurrency}w' for k, v in by_channel.items()} }",
            flush=True,
        )
        if total_pending == 0:
            return self._write_rows_jsonl(list(rows_by_key.values()))

        pool = ThreadPoolExecutor(max_workers=active_workers)
        all_futs: dict[Future[dict | None], tuple[TaskInstance, str]] = {}
        halted_models: dict[str, str] = {}
        halted_path = self.out_dir / "halted_groups.json"
        if halted_path.is_file():
            halted_path.unlink()

        def _exec_one(inst: TaskInstance, method: str) -> dict | None:
            with self._write_lock:
                if inst.model in halted_models:
                    return None
            art_dir = self._artifact_dir(inst, method)
            art_dir.mkdir(parents=True, exist_ok=True)
            has_gold = bool(inst.gold_patch_path and inst.gold_patch_path.is_file())
            t0 = time.time()
            try:
                res = fn(inst, method, art_dir)
                res.has_gold_patch = has_gold
            except InsufficientBalanceError as exc:
                reason_msg = str(exc)[:400]
                with self._write_lock:
                    first_halt = inst.model not in halted_models
                    halted_models[inst.model] = reason_msg
                    tmp_h = halted_path.with_suffix(".json.tmp")
                    tmp_h.write_text(json.dumps(halted_models, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                    os.replace(tmp_h, halted_path)
                if first_halt:
                    print(
                        f"[HALT] Model '{inst.model}' stopped due to insufficient balance: {reason_msg}\n"
                        f"[HALT] Remaining queued jobs for '{inst.model}' will be skipped cleanly; "
                        f"re-run with `--resume` after topping up.",
                        flush=True,
                    )
                res = MethodResult(
                    id=inst.id,
                    benchmark=inst.benchmark,
                    model=inst.model,
                    slug=inst.slug,
                    language=inst.language,
                    method=method,
                    status="api_error",
                    duration_s=time.time() - t0,
                    token_usage=exc.usage or TokenUsage(),
                    cost_usd=exc.cost_usd,
                    has_gold_patch=has_gold,
                    reason=f"insufficient_balance: {reason_msg}",
                )
            except LLMAPIError as exc:
                # Only exhausted upstream API/network calls map to api_error; programming bugs propagate directly.
                res = MethodResult(
                    id=inst.id,
                    benchmark=inst.benchmark,
                    model=inst.model,
                    slug=inst.slug,
                    language=inst.language,
                    method=method,
                    status="api_error",
                    duration_s=time.time() - t0,
                    token_usage=exc.usage or TokenUsage(),
                    cost_usd=exc.cost_usd,
                    has_gold_patch=has_gold,
                    reason=str(exc)[:400],
                )
            flat = res.to_flat_dict()
            flat["artifact_dir"] = str(art_dir.relative_to(self.out_dir))
            # Unique path per job -> atomic write without global lock
            self._persist_single(inst, method, flat)
            with self._write_lock:
                rows_by_key[(inst.id, method)] = flat
                with jsonl_path.open("a", encoding="utf-8") as jf:
                    jf.write(json.dumps(flat, ensure_ascii=False) + "\n")
                now_ts = time.monotonic()
                if self.live_report and (now_ts - self._last_report_ts >= self.live_report_interval_s):
                    self._last_report_ts = now_ts
                    if self.resume:
                        refresh_reports_from_runs(self.out_dir)
                    else:
                        write_all_reports(list(rows_by_key.values()), self.out_dir)
            print(
                f"[{flat['status'].upper():4s}] {inst.id} | {method:19s} | "
                f"{flat['duration_s']:6.1f}s | tok={flat['total_tokens']:8d} | "
                f"${flat['cost_usd']:.4f} | sig={flat['buggy_signal_count']} f2p={flat['n_fail_to_pass']} "
                f"both_failed={flat['n_both_failed']} diverged={flat['n_diverged']} ungraded={flat['n_ungraded']}",
                flush=True,
            )
            return flat

        try:
            # Round-robin across channels so no channel starves in the shared local worker pool.
            queues = [list(cjobs) for cjobs in by_channel.values()]
            while any(queues):
                for q in queues:
                    if q:
                        inst, method = q.pop(0)
                        fut = pool.submit(_exec_one, inst, method)
                        all_futs[fut] = (inst, method)
            for fut in as_completed(all_futs):
                fut.result()
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            GLOBAL_PREPARED_CACHE.cleanup()

        if self.resume:
            return self.rebuild_results_jsonl()
        return self._write_rows_jsonl(list(rows_by_key.values()))
