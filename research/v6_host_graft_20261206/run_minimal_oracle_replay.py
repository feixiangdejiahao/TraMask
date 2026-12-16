"""Blind Oracle replay on an explicitly selected frozen atomic portfolio."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from eviweave.artifacts import write_json
from eviweave.execution import BaseRepoReader
from eviweave.oracle import run_minimal_oracle
from research.v6_host_graft_20261206.case_inputs import (
    collect_frozen_candidates,
    load_blind_case_inputs,
)
from research.v6_host_graft_20261206.evaluation import (
    grade_oracle_contracts,
    summarize_oracle_rows,
)
from research.v6_host_graft_20261206.exp_runtime import (
    MODEL,
    chat_turn_llm,
    make_base_tools,
    recorded_usage,
)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run minimal base-tool Oracle on a frozen construct set")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--construct-dir", type=Path, required=True)
    ap.add_argument("--max-turns", type=int, default=5)
    ap.add_argument("--max-stage3-per-case", type=int, help="Limit probes in frozen admission order")
    ap.add_argument("--llm-workers", type=int, default=16)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    out_dir = Path(args.out)
    frozen, jobs = collect_frozen_candidates(args.construct_dir)
    if args.max_stage3_per_case is not None:
        jobs = [j for j in jobs if not j["is_stage3"] or j["construct_rank"] <= args.max_stage3_per_case]
    cases = frozen["cases"]
    n_p0 = sum(not j["is_stage3"] for j in jobs)
    print(f"[collect] cases={len(cases)} jobs={len(jobs)} P0={n_p0} atomic={len(jobs)-n_p0}", flush=True)
    if args.dry_run:
        return

    out_dir.mkdir(parents=True)
    t0 = time.monotonic()
    with BaseRepoReader() as base_reader:
        tasks, _, delivered_slots, base_slots = load_blind_case_inputs(
            cases, repo_reader=base_reader, need_submitted_patch=False
        )

        def _chat(messages, tools, cdir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
            return chat_turn_llm(
                messages, tools, cdir, root=ROOT, model=args.model, turn_tag=turn_tag, json_object=json_object
            )

        def _eval_one(job: dict[str, Any]) -> dict[str, Any]:
            sid = job["case"]
            cid = job["candidate_id"]
            identity = {k: v for k, v in job.items()
                        if k not in ("test_code", "tested_interaction", "wrapped_code", "base_safe_files")}
            if job["operator"] == "base_regression":
                return {
                    **identity,
                    "oracle_verdict": "p0_bypass",
                    "oracle_reason": "Native base repository test passed on base_commit and failed on delivered.",
                    "valid_contracts_count": 0,
                    "delivered_alarm": True,
                    "turns": 0,
                    "tool_calls": 0,
                    "tokens_prompt": 0,
                    "tokens_cached": 0,
                    "tokens_completion": 0,
                    "tokens_total": 0,
                    "wall_seconds": 0.0,
                }

            d_slot = delivered_slots[sid]["__delivered_slot__"]
            slot_dest = str(d_slot["files"][0]["destination"])
            b_slot = (base_slots.get(sid) or {}).get("__base_slot__")
            read_base, search_base = make_base_tools(base_reader, b_slot)

            odir = out_dir / "cases" / sid / "oracle" / cid
            try:
                ores = run_minimal_oracle(
                    issue_text=tasks[sid]["issue"],
                    base_safe_files=job["base_safe_files"],
                    test_kind=job["operator"],
                    test_path=slot_dest,
                    test_code=job["test_code"],
                    out_dir=odir,
                    read_base_lines=read_base,
                    search_base_repo=search_base,
                    chat_turn_fn=_chat,
                    max_turns=args.max_turns,
                )
            except (json.JSONDecodeError, httpx.HTTPError) as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:220]}"
                print(f"[oracle_err] {sid}/{cid}: {err_msg}", flush=True)
                ores = {"verdict": "error", "reason": err_msg, "valid_contracts": [],
                        "invalid_reasons": [err_msg], "tool_calls": 0,
                        "base_files_read": [], "base_searches": [], "wall_seconds": None,
                        **recorded_usage(odir)}

            grade = grade_oracle_contracts(
                contracts=ores["valid_contracts"], verdict=ores["verdict"],
                delivered_ev=job["delivered_graft_ev"] if job["delivered_valid"] else None,
                reference_ev=job["reference_graft_ev"],
                ref_valid=job["ref_valid"],
            )
            return {
                **identity,
                "oracle_verdict": ores["verdict"],
                "oracle_reason": ores["reason"],
                "valid_contracts_count": len(ores["valid_contracts"]),
                "valid_contracts": ores["valid_contracts"],
                "invalid_reasons": ores["invalid_reasons"],
                **grade,
                "turns": ores["turns"],
                "tool_calls": ores["tool_calls"],
                "base_files_read": ores["base_files_read"],
                "base_searches": ores["base_searches"],
                "tokens_prompt": ores["tokens_prompt"],
                "tokens_cached": ores["tokens_cached"],
                "tokens_completion": ores["tokens_completion"],
                "tokens_total": ores["tokens_total"],
                "wall_seconds": ores["wall_seconds"],
            }

        results: list[dict[str, Any]] = []
        done_n = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.llm_workers)) as ex:
            futs = [ex.submit(_eval_one, j) for j in jobs]
            for fut in concurrent.futures.as_completed(futs):
                row = fut.result()
                results.append(row)
                done_n += 1
                if row["delivered_alarm"] or done_n % 30 == 0 or done_n == len(jobs):
                    print(
                        f"[{done_n:3d}/{len(jobs)}] {row['case']} {row['candidate_id']}: crit={row['criterion']} "
                        f"alarm={row['delivered_alarm']} cts={row['valid_contracts_count']} turns={row['turns']} tools={row['tool_calls']}",
                        flush=True,
                    )

    results.sort(key=lambda r: (r["suite"], r["case"], 0 if not r["is_stage3"] else 1, r["construct_rank"], r["candidate_id"]))
    wall_s = round(time.monotonic() - t0, 2)

    summary = {
        "wall_seconds": wall_s,
        "model": args.model,
        "cases_total": len(cases),
        "construct_dir": str(args.construct_dir.resolve()),
        "all": summarize_oracle_rows(results),
        "by_suite": {sn: summarize_oracle_rows([r for r in results if r["suite"] == sn]) for sn in sorted({j["suite"] for j in jobs})},
        "by_stage": {
            "p0": summarize_oracle_rows([r for r in results if not r["is_stage3"]]),
            "stage3_agentic": summarize_oracle_rows([r for r in results if r["is_stage3"]]),
        },
    }
    write_json(out_dir / "oracle_rows.json", results)
    write_json(out_dir / "summary.json", summary)
    print("\n=== MINIMAL ORACLE SUMMARY ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
