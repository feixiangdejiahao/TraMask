#!/usr/bin/env python3
"""Zero-dependency high-concurrency OpenAI /v1/chat/completions batch runner.

Designed to run on a remote intranet server with high-concurrency API access
and no Docker images or EviWeave data snapshots.

Usage:
  export EVIWEAVE_REMOTE_BASE_URL="http://intranet-host/v1"
  export EVIWEAVE_REMOTE_API_KEY="sk-..."
  export EVIWEAVE_REMOTE_MODEL="deepseek-v4.1-flash"   # optional override
  python3 remote_runner/run_batch.py remote_runs/<run_id> --concurrency 64
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

import httpx


def _resolve_endpoint(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    if not urlsplit(url).path:
        url += "/v1"
    return url + "/chat/completions"


def _payload_sha256(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _read_jsonl_gz(path: Path) -> list[dict]:
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _write_jsonl_gz(path: Path, rows: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=6) as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    tmp.replace(path)


def _extract_usage(resp_obj: dict | None) -> dict:
    if not isinstance(resp_obj, dict):
        return {"prompt": 0, "completion": 0, "reasoning": 0, "total": 0}
    u = resp_obj.get("usage") or {}
    details = u.get("completion_tokens_details") or {}
    return {
        "prompt": int(u.get("prompt_tokens") or 0),
        "completion": int(u.get("completion_tokens") or 0),
        "reasoning": int(details.get("reasoning_tokens") or 0),
        "total": int(u.get("total_tokens") or 0),
    }


async def _run_all(
    jobs: list[dict],
    endpoint: str,
    api_key: str,
    model_override: str | None,
    concurrency: int,
    timeout_sec: float,
    existing_ok: dict[str, dict],
) -> tuple[list[dict], float]:
    sem = asyncio.Semaphore(concurrency)
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    limits = httpx.Limits(
        max_connections=concurrency + 16,
        max_keepalive_connections=min(concurrency, 64),
    )
    timeout = httpx.Timeout(timeout_sec, connect=20.0)
    pending = [j for j in jobs if j["job_id"] not in existing_ok]
    total_pending = len(pending)
    completed = 0
    t_wall0 = time.monotonic()

    async def _send_one(client: httpx.AsyncClient, job: dict) -> dict:
        nonlocal completed
        payload = dict(job["payload"])
        if model_override:
            payload["model"] = model_override
        t0 = time.monotonic()
        status = 0
        resp_json = None
        err_msg = ""
        async with sem:
            try:
                r = await client.post(endpoint, headers=headers, json=payload)
                status = r.status_code
                if status == 200:
                    resp_json = r.json()
                else:
                    err_msg = f"HTTP {status}: {r.text[:300]}"
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:300]}"
        elapsed = round(time.monotonic() - t0, 3)
        completed += 1
        if completed % 10 == 0 or completed == total_pending:
            wall = round(time.monotonic() - t_wall0, 1)
            print(
                f"[remote] {completed}/{total_pending} done (wall={wall}s, last={job['job_id']} status={status} {elapsed}s)",
                flush=True,
            )
        return {
            "job_id": job["job_id"],
            "request_sha256": job["request_sha256"],
            "meta": job.get("meta", {}),
            "model_used": payload.get("model", ""),
            "http_status": status,
            "elapsed_seconds": elapsed,
            "error": err_msg,
            "usage": _extract_usage(resp_json),
            "response": resp_json,
        }

    results_by_id = dict(existing_ok)
    if pending:
        async with httpx.AsyncClient(limits=limits, timeout=timeout) as client:
            tasks = [asyncio.create_task(_send_one(client, job)) for job in pending]
            for coro in asyncio.as_completed(tasks):
                rec = await coro
                results_by_id[rec["job_id"]] = rec

    ordered = [results_by_id[j["job_id"]] for j in jobs]
    return ordered, round(time.monotonic() - t_wall0, 2)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="Directory containing requests.jsonl.gz")
    parser.add_argument("--concurrency", type=int, default=64)
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--base-url", default=os.environ.get("EVIWEAVE_REMOTE_BASE_URL", ""))
    parser.add_argument(
        "--api-key",
        default=os.environ.get("EVIWEAVE_REMOTE_API_KEY")
        or os.environ.get("OPENAI_API_KEY", ""),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("EVIWEAVE_REMOTE_MODEL", ""),
        help="Optional model name override for every request",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Keep existing http_status==200 responses and run only missing/failed job_ids",
    )
    args = parser.parse_args()

    if not args.base_url or not args.api_key:
        sys.exit(
            "ERROR: set EVIWEAVE_REMOTE_BASE_URL and EVIWEAVE_REMOTE_API_KEY "
            "(or pass --base-url / --api-key)."
        )

    req_path = args.run_dir / "requests.jsonl.gz"
    resp_path = args.run_dir / "responses.jsonl.gz"
    if not req_path.is_file():
        sys.exit(f"ERROR: missing {req_path}")

    jobs = _read_jsonl_gz(req_path)
    for job in jobs:
        expected = _payload_sha256(job["payload"])
        if job.get("request_sha256") != expected:
            raise ValueError(f"SHA256 mismatch on {job['job_id']}")

    existing_ok: dict[str, dict] = {}
    if args.resume and resp_path.is_file():
        by_id = {j["job_id"]: j["request_sha256"] for j in jobs}
        for rec in _read_jsonl_gz(resp_path):
            jid = rec.get("job_id")
            if (
                jid in by_id
                and rec.get("http_status") == 200
                and rec.get("request_sha256") == by_id[jid]
            ):
                existing_ok[jid] = rec
        print(f"[remote] --resume: reusing {len(existing_ok)}/{len(jobs)} ok responses", flush=True)
    elif resp_path.exists() and not args.resume:
        sys.exit(
            f"ERROR: {resp_path} already exists. Use a new run_id or pass --resume explicitly."
        )

    endpoint = _resolve_endpoint(args.base_url)
    model_override = args.model.strip() or None
    print(
        f"[remote] run_dir={args.run_dir} jobs={len(jobs)} pending={len(jobs) - len(existing_ok)} "
        f"concurrency={args.concurrency} model={model_override or '(per-request)'} endpoint={endpoint}",
        flush=True,
    )

    ordered, wall_sec = asyncio.run(
        _run_all(
            jobs,
            endpoint,
            args.api_key,
            model_override,
            args.concurrency,
            args.timeout,
            existing_ok,
        )
    )
    _write_jsonl_gz(resp_path, ordered)

    ok_rows = [r for r in ordered if r["http_status"] == 200]
    err_rows = [r for r in ordered if r["http_status"] != 200]
    latencies = sorted(r["elapsed_seconds"] for r in ok_rows)
    p50 = latencies[len(latencies) // 2] if latencies else 0.0
    p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    summary = {
        "run_id": args.run_dir.name,
        "total_jobs": len(ordered),
        "ok": len(ok_rows),
        "failed": len(err_rows),
        "reused_on_resume": len(existing_ok),
        "concurrency": args.concurrency,
        "model_override": model_override,
        "wall_seconds": wall_sec,
        "p50_seconds": p50,
        "p95_seconds": p95,
        "prompt_tokens": sum(r["usage"]["prompt"] for r in ok_rows),
        "completion_tokens": sum(r["usage"]["completion"] for r in ok_rows),
        "reasoning_tokens": sum(r["usage"]["reasoning"] for r in ok_rows),
        "total_tokens": sum(r["usage"]["total"] for r in ok_rows),
        "errors_sample": [
            {"job_id": r["job_id"], "status": r["http_status"], "error": r["error"]}
            for r in err_rows[:10]
        ],
    }
    (args.run_dir / "run_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print("\n=== REMOTE BATCH SUMMARY ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    if err_rows:
        sys.exit(2)


if __name__ == "__main__":
    main()
