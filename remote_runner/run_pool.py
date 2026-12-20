#!/usr/bin/env python3
"""Run multiple remote_runner batches through one fixed-size worker pool.

HTTP 504 responses are re-queued immediately. All runs share the same worker
pool, so pending work from one batch can use slots freed while another batch is
waiting for retries.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time

import httpx

from run_batch import (
    _extract_usage,
    _payload_sha256,
    _read_jsonl_gz,
    _resolve_endpoint,
    _write_jsonl_gz,
)


@dataclass
class BatchState:
    run_dir: Path
    jobs: list[dict]
    order: list[str]
    results: dict[str, dict]
    reused_ok: int
    pending_jobs: list[dict]
    dirty: bool
    checkpoint_path: Path


def _write_json(path: Path, value: dict) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _read_checkpoint(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    records = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                record = json.loads(line)
                records[record["job_id"]] = record
    return records


def _load_state(
    run_dir: Path, state_dir: Path, prior_errors: bool
) -> BatchState:
    requests_path = run_dir / "requests.jsonl.gz"
    responses_path = run_dir / "responses.jsonl.gz"
    jobs = _read_jsonl_gz(requests_path)
    order = [job["job_id"] for job in jobs]
    request_sha = {job["job_id"]: job["request_sha256"] for job in jobs}

    for job in jobs:
        actual = _payload_sha256(job["payload"])
        if actual != job["request_sha256"]:
            raise ValueError(f"request SHA256 mismatch on {job['job_id']}")

    results: dict[str, dict] = {}
    if responses_path.is_file():
        for record in _read_jsonl_gz(responses_path):
            job_id = record["job_id"]
            if request_sha.get(job_id) == record.get("request_sha256"):
                results[job_id] = record

    checkpoint_path = state_dir / f"{run_dir.name}.jsonl"
    for job_id, record in _read_checkpoint(checkpoint_path).items():
        if request_sha.get(job_id) == record.get("request_sha256"):
            results[job_id] = record

    reused_ok = 0
    pending = []
    for job in jobs:
        existing = results.get(job["job_id"])
        if existing and existing.get("http_status") == 200:
            reused_ok += 1
            continue

        attempt_errors = []
        if prior_errors and existing and existing.get("http_status") != 200:
            attempt_errors.append(
                {
                    "attempt": 0,
                    "http_status": existing.get("http_status", 0),
                    "elapsed_seconds": existing.get("elapsed_seconds", 0.0),
                    "error": existing.get("error", "previous failed attempt"),
                }
            )
        pending.append(
            {
                "run_index": -1,
                "job_id": job["job_id"],
                "request_sha256": job["request_sha256"],
                "payload": job["payload"],
                "meta": job.get("meta", {}),
                "attempts": 0,
                "attempt_errors": attempt_errors,
                "existing": existing,
            }
        )
    return BatchState(
        run_dir=run_dir,
        jobs=jobs,
        order=order,
        results=results,
        reused_ok=reused_ok,
        pending_jobs=pending,
        dirty=bool(pending),
        checkpoint_path=checkpoint_path,
    )


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def _write_batch_output(
    state: BatchState,
    model: str,
    concurrency: int,
    max_attempts: int,
    pool_elapsed: float,
) -> None:
    missing = [job_id for job_id in state.order if job_id not in state.results]
    if missing:
        raise ValueError(f"unresolved jobs in {state.run_dir}: {missing[:5]}")

    rows = [state.results[job_id] for job_id in state.order]
    _write_jsonl_gz(state.run_dir / "responses.jsonl.gz", rows)

    ok_rows = [row for row in rows if row["http_status"] == 200]
    error_rows = [row for row in rows if row["http_status"] != 200]
    latencies = [row["elapsed_seconds"] for row in ok_rows]
    summary = {
        "run_id": state.run_dir.name,
        "total_jobs": len(rows),
        "ok": len(ok_rows),
        "failed": len(error_rows),
        "reused_on_resume": state.reused_ok,
        "concurrency": concurrency,
        "model_override": model,
        "pool_elapsed_seconds": round(pool_elapsed, 2),
        "p50_seconds": _percentile(latencies, 0.50) if latencies else 0.0,
        "p95_seconds": _percentile(latencies, 0.95) if latencies else 0.0,
        "prompt_tokens": sum(row["usage"]["prompt"] for row in ok_rows),
        "completion_tokens": sum(row["usage"]["completion"] for row in ok_rows),
        "reasoning_tokens": sum(row["usage"]["reasoning"] for row in ok_rows),
        "total_tokens": sum(row["usage"]["total"] for row in ok_rows),
        "retry_policy": {
            "retry_statuses": [504],
            "max_attempts": max_attempts,
        },
        "errors_sample": [
            {
                "job_id": row["job_id"],
                "status": row["http_status"],
                "attempts": row.get("attempts", 0),
                "error": row["error"],
            }
            for row in error_rows[:10]
        ],
    }
    _write_json(state.run_dir / "run_summary.json", summary)


async def _run_pool(args: argparse.Namespace) -> int:
    if not args.base_url or not args.api_key:
        raise ValueError(
            "set EVIWEAVE_REMOTE_BASE_URL and EVIWEAVE_REMOTE_API_KEY"
        )

    state_dir: Path = args.state_dir
    state_dir.mkdir(parents=True, exist_ok=True)
    states = [
        _load_state(run_dir, state_dir, prior_errors=args.resume_failed)
        for run_dir in args.run_dirs
    ]

    queue: asyncio.Queue = asyncio.Queue()
    pending_total = 0
    reused_total = 0
    for run_index, state in enumerate(states):
        reused_total += state.reused_ok
        for job in state.pending_jobs:
            job["run_index"] = run_index
            queue.put_nowait(job)
            pending_total += 1

    print(
        f"[pool] runs={len(states)} jobs={sum(len(s.jobs) for s in states)} "
        f"reused={reused_total} pending={pending_total} "
        f"workers={args.concurrency} timeout={args.timeout}s "
        f"max_attempts={args.max_attempts}",
        flush=True,
    )
    if pending_total == 0:
        return 0

    endpoint = _resolve_endpoint(args.base_url)
    headers = {
        "Authorization": f"Bearer {args.api_key}",
        "Content-Type": "application/json",
    }
    limits = httpx.Limits(
        max_connections=args.concurrency + 16,
        max_keepalive_connections=min(args.concurrency, 64),
    )
    timeout = httpx.Timeout(args.timeout, connect=20.0)
    model_override = args.model.strip() or None

    active = 0
    max_active = 0
    final_completed = 0
    attempts_completed = 0
    retries = 0
    wall_started = time.monotonic()

    async def send_attempt(
        client: httpx.AsyncClient, job: dict
    ) -> tuple[dict, int]:
        nonlocal active, max_active, attempts_completed
        payload = dict(job["payload"])
        if model_override:
            payload["model"] = model_override

        active += 1
        max_active = max(max_active, active)
        started_at = time.monotonic()
        status = 0
        response_json = None
        error = ""
        try:
            response = await client.post(
                endpoint, headers=headers, json=payload
            )
            status = response.status_code
            if status == 200:
                response_json = response.json()
            else:
                error = f"HTTP {status}: {response.text[:300]}"
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:300]}"
        finally:
            active -= 1
            attempts_completed += 1
        elapsed = round(time.monotonic() - started_at, 3)
        return (
            {
                "job_id": job["job_id"],
                "request_sha256": job["request_sha256"],
                "meta": job["meta"],
                "model_used": payload.get("model", ""),
                "http_status": status,
                "elapsed_seconds": elapsed,
                "error": error,
                "usage": _extract_usage(response_json),
                "response": response_json,
            },
            status,
        )

    async def checkpoint(job: dict, record: dict) -> None:
        state = states[job["run_index"]]
        state.results[job["job_id"]] = record
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with state.checkpoint_path.open("a", encoding="utf-8") as handle:
            handle.write(line)
            handle.flush()

    async def worker(
        client: httpx.AsyncClient, sentinel: object
    ) -> None:
        nonlocal final_completed, retries
        while True:
            job = await queue.get()
            if job is sentinel:
                queue.task_done()
                return

            job["attempts"] += 1
            record, status = await send_attempt(client, job)
            record["attempts"] = job["attempts"]
            record["attempt_errors"] = list(job["attempt_errors"])
            completed_now = False

            retry = status in retry_statuses and job["attempts"] < args.max_attempts
            if retry:
                job["attempt_errors"].append(
                    {
                        "attempt": job["attempts"],
                        "http_status": status,
                        "elapsed_seconds": record["elapsed_seconds"],
                        "error": record["error"],
                    }
                )
                retries += 1
                queue.put_nowait(job)
            else:
                await checkpoint(job, record)
                final_completed += 1
                completed_now = True

            if attempts_completed % 10 == 0 or (
                completed_now and final_completed == pending_total
            ):
                elapsed = round(time.monotonic() - wall_started, 1)
                print(
                    f"[pool] final={final_completed}/{pending_total} "
                    f"attempts={attempts_completed} retries={retries} "
                    f"active={active} queued={queue.qsize()} wall={elapsed}s",
                    flush=True,
                )
            queue.task_done()

    retry_statuses = {504}
    sentinel = object()
    async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
        workers = [
            asyncio.create_task(worker(client, sentinel))
            for _ in range(args.concurrency)
        ]
        await queue.join()
        for _ in workers:
            queue.put_nowait(sentinel)
        await asyncio.gather(*workers)

    pool_elapsed = time.monotonic() - wall_started
    for state in states:
        if state.dirty:
            _write_batch_output(
                state,
                args.model,
                args.concurrency,
                args.max_attempts,
                pool_elapsed,
            )

    unresolved = sum(
        1
        for state in states
        for job_id in state.order
        if job_id not in state.results
    )
    print(
        f"[pool] complete active_max={max_active} final={final_completed} "
        f"attempts={attempts_completed} retries={retries} "
        f"wall={pool_elapsed:.1f}s unresolved={unresolved}",
        flush=True,
    )
    return 0 if unresolved == 0 else 2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dirs", nargs="+", type=Path)
    parser.add_argument("--concurrency", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--base-url", default=os.environ.get("EVIWEAVE_REMOTE_BASE_URL", ""))
    parser.add_argument(
        "--api-key",
        default=os.environ.get("EVIWEAVE_REMOTE_API_KEY")
        or os.environ.get("OPENAI_API_KEY", ""),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("EVIWEAVE_REMOTE_MODEL", ""),
    )
    parser.add_argument("--max-attempts", type=int, default=4)
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path("/tmp/eviweave_pool_state"),
    )
    parser.add_argument(
        "--resume-failed",
        action="store_true",
        help="Retain prior failure records in attempt history when they exist.",
    )
    args = parser.parse_args()
    try:
        sys.exit(asyncio.run(_run_pool(args)))
    except (FileNotFoundError, ValueError) as exc:
        sys.exit(f"ERROR: {exc}")


if __name__ == "__main__":
    main()
