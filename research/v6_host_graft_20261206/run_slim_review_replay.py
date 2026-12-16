"""Review only alarms bound to the same frozen portfolio as the Oracle replay."""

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

from eviweave.artifacts import read_json, write_json
from eviweave.execution import BaseRepoReader
from eviweave.review import run_slim_review
from research.v6_host_graft_20261206.case_inputs import (
    collect_frozen_candidates,
    load_blind_case_inputs,
)
from research.v6_host_graft_20261206.evaluation import (
    grade_review,
    summarize_review_rows,
)
from research.v6_host_graft_20261206.exp_runtime import (
    MODEL,
    chat_turn_llm,
    make_base_tools,
    recorded_usage,
    run_base_anchor,
)


def bind_oracle_rows(jobs, rows, target):
    index = {(j["case"], j["candidate_id"]): j for j in jobs}
    alarms, bypass = [], []
    for row in rows:
        key = row["case"], row["candidate_id"]
        job = index.pop(key)
        if not job["is_stage3"]:
            if target == "delivered":
                bypass.append(job)
            continue
        if job["frozen_id"] != row.get("frozen_id"):
            raise ValueError(f"{key}: Oracle rows require the original matching frozen test and events")
        failing = row["failing_" + target]
        if failing:
            alarms.append({**row, **job, "_target_failing": failing})
    return alarms, bypass


def main() -> None:
    ap = argparse.ArgumentParser(description="Run Slim 3-Principle Review Gate + base_anchor on Oracle alarms")
    ap.add_argument("--oracle-rows", type=Path, required=True)
    ap.add_argument("--construct-dir", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--max-turns", type=int, default=5)
    ap.add_argument("--llm-workers", type=int, default=16)
    ap.add_argument("--docker-workers", type=int, default=8)
    ap.add_argument("--skip-base-anchor", action="store_true")
    ap.add_argument(
        "--reuse-base-anchor-dir",
        default="",
        help="Optional prior review output directory whose `cases/<sid>/base_anchor/<cid>/base_anchor.json` receipts can be reused.",
    )
    ap.add_argument(
        "--target",
        choices=("delivered", "reference"),
        default="delivered",
        help="Choose one target for blind review.",
    )
    args = ap.parse_args()

    out_dir = Path(args.out)
    reuse_root = Path(args.reuse_base_anchor_dir) if args.reuse_base_anchor_dir else None
    oracle_rows = read_json(args.oracle_rows)
    _, jobs = collect_frozen_candidates(args.construct_dir)
    alarms, base_regs = bind_oracle_rows(jobs, oracle_rows, args.target)

    alarm_cases = sorted({r["case"] for r in alarms})
    print(f"[load target={args.target}] total_rows={len(oracle_rows)} | base_reg={len(base_regs)} | stage3_alarms={len(alarms)} across {len(alarm_cases)} cases", flush=True)

    if args.dry_run:
        return
    out_dir.mkdir(parents=True)

    t0 = time.monotonic()
    with BaseRepoReader() as base_reader:
        tasks, _, delivered_slots, base_slots = load_blind_case_inputs(
            alarm_cases, repo_reader=base_reader, need_submitted_patch=False
        )

        # Phase 1: Parallel on-demand `base_anchor` execution (reusing prior `base_anchor.json` when available)
        base_anchor_by_cid: dict[str, tuple[dict[str, Any] | None, bool | None]] = {}
        if not args.skip_base_anchor:
            t_ba = time.monotonic()
            def _run_ba(r: dict[str, Any]) -> tuple[str, dict[str, Any] | None, bool | None]:
                sid = r["case"]
                cid = r["candidate_id"]
                b_slot = (base_slots.get(sid) or {}).get("__base_slot__")
                code = r["wrapped_code"]
                target_ev = r["reference_graft_ev"] if args.target == "reference" else r["delivered_graft_ev"]
                reuse_dir = (reuse_root / "cases" / sid / "base_anchor" / cid) if reuse_root else None
                bev, beq = run_base_anchor(
                    b_slot,
                    code,
                    target_ev,
                    out_dir / "cases" / sid / "base_anchor" / cid,
                    None,
                    reuse_dir=reuse_dir,
                )
                return cid, bev, beq

            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.docker_workers)) as dex:
                for cid, bev, beq in dex.map(_run_ba, alarms):
                    base_anchor_by_cid[cid] = (bev, beq)
            n_clean_ba = sum(1 for v in base_anchor_by_cid.values() if v[0] is not None)
            print(f"[base_anchor] clean={n_clean_ba}/{len(alarms)} in {time.monotonic() - t_ba:.1f}s", flush=True)

        def _chat(messages, tools, cdir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
            return chat_turn_llm(
                messages, tools, cdir, root=ROOT, model=args.model, turn_tag=turn_tag, json_object=json_object
            )

        # Phase 2: Parallel Slim 3-Principle Review Gate with constant `base_commit` tools
        def _review_one(r: dict[str, Any]) -> dict[str, Any]:
            sid = r["case"]
            cid = r["candidate_id"]
            slot_dest = str(delivered_slots[sid]["__delivered_slot__"]["files"][0]["destination"])
            b_slot = (base_slots.get(sid) or {}).get("__base_slot__")
            read_base, search_base = make_base_tools(base_reader, b_slot)

            bev, beq = base_anchor_by_cid.get(cid, (None, None))
            target_ev = r.get("reference_graft_ev") if args.target == "reference" else r.get("delivered_graft_ev")
            failing = list(r.get("_target_failing") or [])
            rdir = out_dir / "cases" / sid / "review" / cid
            try:
                rev = run_slim_review(
                    issue_text=tasks[sid]["issue"],
                    base_safe_files=r["base_safe_files"],
                    test_path=slot_dest,
                    test_code=r["test_code"],
                    delivered_ev=target_ev,
                    failing_contracts=failing,
                    out_dir=rdir,
                    read_base_lines=read_base,
                    search_base_repo=search_base,
                    chat_turn_fn=_chat,
                    tested_interaction=r["tested_interaction"],
                    base_ev=bev,
                    base_equals_new=beq,
                    max_turns=args.max_turns,
                )
            except (json.JSONDecodeError, httpx.HTTPError) as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:200]}"
                print(f"[review_err] {sid}/{cid}: {err_msg}", flush=True)
                rev = {
                    "decision": "error",
                    "confirmed_index": -1,
                    "reason": f"review_error:{err_msg}",
                    **recorded_usage(rdir),
                    "tool_calls": 0,
                    "base_anchor_used": bev is not None,
                    "base_equals_new": beq,
                }

            return {
                "suite": r["suite"],
                "case": sid,
                "candidate_id": cid,
                "operator": r["operator"],
                "raw_oracle_criterion": r["criterion"],
                "obs_diff_deliv_vs_ref": r.get("obs_diff_deliv_vs_ref"),
                "ref_valid": r.get("ref_valid"),
                "base_anchor_used": rev["base_anchor_used"],
                "base_equals_new": rev["base_equals_new"],
                "frozen_id": r["frozen_id"],
                **grade_review(r, rev, target=args.target),
                "turns": rev["turns"],
                "tool_calls": rev["tool_calls"],
                "tokens_prompt": rev["tokens_prompt"],
                "tokens_cached": rev["tokens_cached"],
                "tokens_completion": rev["tokens_completion"],
                "tokens_total": rev["tokens_total"],
            }

        review_rows: list[dict[str, Any]] = []
        done = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.llm_workers)) as lex:
            futs = [lex.submit(_review_one, r) for r in alarms]
            for fut in concurrent.futures.as_completed(futs):
                rr = fut.result()
                review_rows.append(rr)
                done += 1
                print(
                    f"[{done:2d}/{len(alarms)}] {rr['case']} {rr['candidate_id']}: raw={rr['raw_oracle_criterion']} "
                    f"-> {rr['review_decision']} (final={rr['final_criterion']}, ba={rr['base_anchor_used']}/{rr['base_equals_new']}, tools={rr['tool_calls']})",
                    flush=True,
                )

    review_rows.extend(base_regs)

    review_rows.sort(key=lambda x: (x["suite"], x["case"], x["candidate_id"]))
    wall_s = round(time.monotonic() - t0, 2)

    summary = {
        "wall_seconds": wall_s,
        "model": args.model,
        "target": args.target,
        "construct_dir": str(args.construct_dir.resolve()),
        "oracle_rows": str(args.oracle_rows.resolve()),
        "all": summarize_review_rows(review_rows, target=args.target),
        "by_suite": {
            sn: summarize_review_rows([r for r in review_rows if r["suite"] == sn], target=args.target)
            for sn in sorted({r["suite"] for r in oracle_rows})
        },
    }
    write_json(out_dir / "review_rows.json", review_rows)
    if args.target == "delivered":
        decisions = {(r["case"], r["candidate_id"]): r for r in review_rows}
        graded = []
        for row in oracle_rows:
            if row["is_stage3"]:
                key = row["case"], row["candidate_id"]
                decision = decisions[key] if row["delivered_alarm"] else grade_review(row, None)
                graded.append({**row, **decision, "oracle_criterion": row["criterion"]})
            else:
                graded.append(row)
        write_json(out_dir / "graded_rows.json", graded)
    else:
        write_json(out_dir / "reference_review_rows.json", review_rows)
    write_json(out_dir / "summary.json", summary)
    print("\n=== SLIM REVIEW GATE END-TO-END SUMMARY ===")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
