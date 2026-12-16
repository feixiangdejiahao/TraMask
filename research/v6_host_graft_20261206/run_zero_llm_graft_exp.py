"""Unified 3-Stage EviWeave Downstream Experiment Driver.

Implements the clean 3-stage pipeline with strict temporal repository anchoring:
  - Step 0 (P0, 0-LLM): Deterministic pre-patch repository-test base-regression check.
  - Step 1 (`agentic_construct`): reads `delivered` (+ `base`), runs probes on `delivered`,
    and freezes blind-safe `base_safe_files` strictly verified in `base_commit`.
  - Step 2 (`oracle`): pre-execution contract synthesis strictly pinned to `base_commit`
    (zero visibility into `submitted_patch`, `delivered` outputs, or `reference`).
  - Step 3 (`review` + `base_anchor`): existential-witness audit (`∃ I* ⊨ S`) on raw alarms
    strictly pinned to `base_commit`.
  - Post-freeze evaluation: grades frozen candidates & confirmed alarms against `reference`
    only after `frozen_portfolio.json` is written. Optionally review the reference separately.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from eviweave.agentic_construct import run_agentic_construct
from eviweave.artifacts import write_json
from eviweave.contracts import typed_equal
from eviweave.execution import BaseRepoReader
from eviweave.oracle import run_minimal_oracle
from eviweave.probe import select_probe_event
from eviweave.review import run_slim_review
from research.v6_host_graft_20261206.case_inputs import (
    DEFAULT_CASES,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    load_blind_case_inputs,
    load_evaluation_context,
    slot_for,
    suite_of,
)
from research.v6_host_graft_20261206.evaluation import (
    evaluate_failing_contracts,
    grade_oracle_contracts,
    grade_p0_reference_result,
    grade_review,
    strip_epoch_ms,
    summarize_pipeline_rows,
)
from research.v6_host_graft_20261206.exp_runtime import (
    MODEL,
    chat_turn_llm,
    make_base_tools,
    recorded_usage,
    run_base_anchor,
    run_in_slot,
)
from research.v6_host_graft_20261206.p0_regression import (
    detect_p0_base_regression,
    has_missing_build_error,
    resolve_inplace_slot,
)


def _cand_raw_code(cand: dict[str, Any]) -> str:
    imp = str(cand.get("stage3_imports") or "").strip()
    body = str(cand.get("stage3_body") or "").strip()
    return (imp + "\n\n" + body).strip() if imp else body


def main() -> None:
    ap = argparse.ArgumentParser(description="EviWeave 3-Stage Downstream Experiment Driver")
    ap.add_argument("--cases", default=",".join(DEFAULT_CASES), help="Comma-separated cases or ALL37")
    ap.add_argument("--out", required=True)
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--max-tests", type=int, default=6)
    ap.add_argument("--construct-max-turns", type=int, default=16)
    ap.add_argument("--oracle-max-turns", type=int, default=5)
    ap.add_argument("--review-max-turns", type=int, default=5)
    ap.add_argument("--construct-only", action="store_true", help="Stop after Step 1 construction and post-freeze reference check")
    ap.add_argument("--review-reference", action="store_true", help="Review reference alarms after freezing")
    ap.add_argument("--case-workers", type=int, default=6)
    ap.add_argument("--docker-workers", type=int, default=8)
    args = ap.parse_args()

    if args.cases.strip().upper() == "ALL37":
        cases = [*SUITE_PY10, *SUITE_HOLDOUT13, *SUITE_DEV14]
    else:
        cases = [c.strip() for c in args.cases.split(",") if c.strip()]
    out_dir = Path(args.out)
    if not cases or len(set(cases)) != len(cases):
        ap.error("Specify distinct case IDs")
    out_dir.mkdir(parents=True)
    t0 = time.monotonic()

    blind_results: dict[str, dict[str, Any]] = {}
    docker_sem = threading.Semaphore(max(1, args.docker_workers))
    done_cases = 0
    done_lock = threading.Lock()

    # Isolate arbitrary test writes, including ignored files and /tmp.
    pool = None
    with BaseRepoReader() as br:
        tasks, pairs_by_case, delivered_slots, base_slots = load_blind_case_inputs(cases, repo_reader=br)

        def _chat_fn(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None, odir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
            return chat_turn_llm(messages, tools, odir, root=ROOT, model=args.model, turn_tag=turn_tag, json_object=json_object)

        def _run_blind_case(sid: str) -> dict[str, Any]:
            nonlocal done_cases
            cdir = out_dir / "cases" / sid
            d_slot = delivered_slots[sid]["__delivered_slot__"]
            b_slot = (base_slots.get(sid) or {}).get("__base_slot__")
            if b_slot is None:
                raise RuntimeError(f"Missing base_commit slot for {sid}")
            d_img, d_head = str(d_slot["checkpoint"]["image_id"]), str(d_slot["checkpoint"]["head"])
            b_img, b_head = str(b_slot["checkpoint"]["image_id"]), str(b_slot["checkpoint"]["head"])

            # --- STEP 0 (P0): Deterministic 0-LLM Base Regression Check ---
            p0_reg = detect_p0_base_regression(
                sid=sid,
                pairs=pairs_by_case[sid],
                submitted_patch=tasks[sid]["submitted_patch"],
                patch_added_files=tasks[sid]["patch_added_files"],
                d_slot=d_slot,
                b_slot=b_slot,
                br=br,
                pool=pool,
                docker_sem=docker_sem,
                cdir=cdir,
                run_in_slot_fn=run_in_slot,
            )
            if p0_reg is not None:
                with done_lock:
                    done_cases += 1
                    print(f"[{done_cases:2d}/{len(cases)}] {sid} ({suite_of(sid)}): P0_BASE_REGRESSION {p0_reg['candidate_id']} (0 LLM)", flush=True)
                return {
                    "case": sid,
                    "p0_base_regression": p0_reg,
                    "admitted": [],
                    "base_safe_files": [],
                    "construct_stats": {"tokens_total": 0, "wall_seconds": 0.0, "p0_base_regression": True},
                    "oracle_by_cid": {},
                    "review_by_cid": {},
                    "base_anchor_by_cid": {},
                }

            # --- STEP 1: Agentic Construct (delivered + base) ---
            def _s1_read(version: str, rel: str, s_ln: int, e_ln: int) -> str:
                img, head = (b_img, b_head) if version == "base" else (d_img, d_head)
                return br.read_lines_at(image_id=img, head=head, rel_path=rel, start_line=s_ln, end_line=e_ln)

            def _s1_search(version: str, pat: str, pfx: str) -> str:
                img, head = (b_img, b_head) if version == "base" else (d_img, d_head)
                return br.search_at(image_id=img, head=head, pattern=pat, path_prefix=pfx)

            def _sym_in_base(sym: str) -> bool:
                return br.symbol_exists_at(image_id=b_img, head=b_head, symbol=sym)

            def _file_in_base(rel: str) -> bool:
                return br.file_exists_at(image_id=b_img, head=b_head, rel_path=rel)

            def _exec_probe(_cid: str, wrapped: str, pdir: Path) -> dict[str, Any]:
                return run_in_slot(d_slot, "delivered", wrapped, pdir, pool, docker_sem=docker_sem)

            def _s1_chat(messages: list[dict[str, Any]], tools: list[dict[str, Any]], adir: Path, turn_tag: str) -> dict[str, Any]:
                return chat_turn_llm(messages, tools, adir, root=ROOT, model=args.model, turn_tag=turn_tag)

            construct_start = time.monotonic()
            try:
                admitted, discovered, c_stats = run_agentic_construct(
                    case_id=sid,
                    issue_text=tasks[sid]["issue"],
                    submitted_patch=tasks[sid]["submitted_patch"],
                    patch_added_files=tasks[sid]["patch_added_files"],
                    pairs=pairs_by_case[sid],
                    delivered_slot=d_slot,
                    out_dir=cdir / "agentic_construct",
                    read_repo_lines=_s1_read,
                    search_repo=_s1_search,
                    symbol_exists_in_base=_sym_in_base,
                    file_exists_in_base=_file_in_base,
                    exec_probe=_exec_probe,
                    chat_turn_fn=_s1_chat,
                    max_tests=args.max_tests,
                    max_turns=args.construct_max_turns,
                )
            except (json.JSONDecodeError, httpx.HTTPError) as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:200]}"
                with done_lock:
                    done_cases += 1
                    print(f"[{done_cases:2d}/{len(cases)}] {sid} ({suite_of(sid)}): CONSTRUCT_ERROR {err_msg}", flush=True)
                return {
                    "case": sid,
                    "admitted": [],
                    "base_safe_files": [],
                    "construct_stats": {"error": err_msg, **recorded_usage(cdir / "agentic_construct" / "agent"),
                                        "wall_seconds": time.monotonic() - construct_start},
                    "oracle_by_cid": {},
                    "review_by_cid": {},
                    "base_anchor_by_cid": {},
                }

            base_safe = list(discovered.get("base_safe_files") or [])
            slot_dest = str(d_slot["files"][0]["destination"])

            if args.construct_only or not admitted:
                with done_lock:
                    done_cases += 1
                    print(f"[{done_cases:2d}/{len(cases)}] {sid} ({suite_of(sid)}): adm={len(admitted)}", flush=True)
                return {
                    "case": sid,
                    "admitted": admitted,
                    "base_safe_files": base_safe,
                    "construct_stats": c_stats,
                    "oracle_by_cid": {},
                    "review_by_cid": {},
                    "base_anchor_by_cid": {},
                }

            # --- STEP 2: Strictly-Blind Pre-Execution Oracle (base_commit ONLY) ---
            read_base, search_base = make_base_tools(br, b_slot)

            def _run_oracle_one(cand: dict[str, Any]) -> tuple[str, dict[str, Any]]:
                cid = cand["candidate_id"]
                try:
                    ores = run_minimal_oracle(
                        issue_text=tasks[sid]["issue"],
                        base_safe_files=base_safe,
                        test_kind="stage3_atomic_test",
                        test_path=slot_dest,
                        test_code=_cand_raw_code(cand),
                        out_dir=cdir / "oracle" / cid,
                        read_base_lines=read_base,
                        search_base_repo=search_base,
                        chat_turn_fn=_chat_fn,
                        max_turns=args.oracle_max_turns,
                    )
                except (json.JSONDecodeError, httpx.HTTPError) as exc:
                    ores = {
                        "verdict": "error",
                        "reason": f"{type(exc).__name__}: {str(exc)[:200]}",
                        "valid_contracts": [],
                        "invalid_reasons": [type(exc).__name__],
                        **recorded_usage(cdir / "oracle" / cid),
                    }
                failing_d = evaluate_failing_contracts(ores["valid_contracts"], cand["delivered_graft_ev"])
                return cid, {"oracle": ores, "failing_delivered": failing_d}

            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(admitted), 4)) as ex2:
                oracle_by_cid = dict(ex2.map(_run_oracle_one, admitted))

            # --- STEP 3: Slim 3-Principle Review Gate + `base_anchor` (base_commit ONLY) ---
            alarms = [cand for cand in admitted if oracle_by_cid[cand["candidate_id"]]["failing_delivered"]]
            review_by_cid: dict[str, dict[str, Any]] = {}
            base_anchor_by_cid: dict[str, tuple[dict[str, Any] | None, bool | None]] = {}

            def _run_review_one(cand: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any] | None, bool | None]:
                cid = cand["candidate_id"]
                bev, beq = run_base_anchor(
                    b_slot,
                    cand["graft_arm_code"],
                    cand["delivered_graft_ev"],
                    cdir / "base_anchor" / cid,
                    pool,
                    docker_sem=docker_sem,
                )
                try:
                    rev = run_slim_review(
                        issue_text=tasks[sid]["issue"],
                        base_safe_files=base_safe,
                        test_path=slot_dest,
                        test_code=_cand_raw_code(cand),
                        delivered_ev=cand["delivered_graft_ev"],
                        failing_contracts=oracle_by_cid[cid]["failing_delivered"],
                        out_dir=cdir / "review" / cid,
                        read_base_lines=read_base,
                        search_base_repo=search_base,
                        chat_turn_fn=_chat_fn,
                        tested_interaction=cand.get("tested_interaction") or "",
                        base_ev=bev,
                        base_equals_new=beq,
                        max_turns=args.review_max_turns,
                    )
                except (json.JSONDecodeError, httpx.HTTPError) as exc:
                    rev = {
                        "decision": "error",
                        "confirmed_index": -1,
                        "reason": f"{type(exc).__name__}: {str(exc)[:200]}",
                        **recorded_usage(cdir / "review" / cid),
                    }
                return cid, rev, bev, beq

            if alarms:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(alarms), 4)) as ex3:
                    for cid, rev, bev, beq in ex3.map(_run_review_one, alarms):
                        review_by_cid[cid] = rev
                        base_anchor_by_cid[cid] = (bev, beq)

            n_conf = sum(1 for r in review_by_cid.values() if r["decision"] == "confirm_alarm")
            with done_lock:
                done_cases += 1
                print(
                    f"[{done_cases:2d}/{len(cases)}] {sid} ({suite_of(sid)}): adm={len(admitted)} "
                    f"ora_alarms={len(alarms)} confirmed={n_conf}",
                    flush=True,
                )
            return {
                "case": sid,
                "admitted": admitted,
                "base_safe_files": base_safe,
                "construct_stats": c_stats,
                "oracle_by_cid": oracle_by_cid,
                "review_by_cid": review_by_cid,
                "base_anchor_by_cid": base_anchor_by_cid,
            }

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(cases), max(1, args.case_workers))) as ex:
            for res in ex.map(_run_blind_case, cases):
                blind_results[res["case"]] = res

        # Freeze blind portfolio BEFORE touching `reference` (including P0 identity & receipt)
        per_case_frozen: dict[str, Any] = {}
        for sid in cases:
            br_s = blind_results[sid]
            entry: dict[str, Any] = {
                "admitted_ids": [c["candidate_id"] for c in br_s["admitted"]],
                "base_safe_files": br_s["base_safe_files"],
                "construct_stats": br_s["construct_stats"],
            }
            p0 = br_s.get("p0_base_regression")
            if p0 is not None:
                entry["p0_base_regression"] = {
                    "candidate_id": p0["candidate_id"],
                    "host_path": p0["host_path"],
                    "rebuilt_base_used": p0["rebuilt_base_used"],
                    "rebuilt_base_receipt": p0["rebuilt_base_receipt"],
                }
            per_case_frozen[sid] = entry

        write_json(out_dir / "frozen_portfolio.json", {
            "cases": cases,
            "model": args.model,
            "construct_only": args.construct_only,
            "per_case": per_case_frozen,
        })

        # --- POST-FREEZE REFERENCE EVALUATION (flattened across all cases) ---
        hist_by_case, _ = load_evaluation_context()
        ref_jobs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        p0_jobs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
        for sid in cases:
            r_slot = slot_for(sid, "reference", hist_by_case)
            p0 = blind_results[sid].get("p0_base_regression")
            if p0 is not None:
                p0_jobs.append((sid, r_slot, p0))
            for cand in blind_results[sid]["admitted"]:
                ref_jobs.append((sid, r_slot, cand))

        def _eval_p0_one(item: tuple[str, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
            sid, r_slot, p0 = item
            r_in = resolve_inplace_slot(p0["host_path"], r_slot)
            r_res = (
                run_in_slot(
                    r_in, "reference", p0["base_code"], out_dir / "post_freeze_reference" / sid / p0["candidate_id"], pool, docker_sem=docker_sem
                )
                if r_in is not None
                else None
            )
            ref_valid, ref_pass, final_crit, ref_status = grade_p0_reference_result(
                r_res,
                command=r_in["command"] if r_in is not None else "",
            )
            return {
                "suite": suite_of(sid),
                "case": sid,
                "candidate_id": p0["candidate_id"],
                "operator": "base_regression",
                "is_stage3": False,
                "host_path": p0["host_path"],
                "rebuilt_base_used": p0["rebuilt_base_used"],
                "rebuilt_base_receipt": p0["rebuilt_base_receipt"],
                "ref_status": ref_status,
                "ref_valid": ref_valid,
                "obs_diff_deliv_vs_ref": ref_pass if ref_valid else None,
                "delivered_graft_ev": None,
                "reference_graft_ev": None,
                "oracle_verdict": "p0_bypass",
                "oracle_criterion": None,
                "delivered_alarm": True,
                "review_decision": "p0_bypass",
                "review_reason": "Native pre-patch repository test passed on base_commit and failed on delivered.",
                "final_criterion": final_crit,
                "oracle_tokens_total": 0,
                "review_tokens_total": 0,
            }

        def _eval_ref_one(item: tuple[str, dict[str, Any], dict[str, Any]]) -> dict[str, Any]:
            sid, r_slot, cand = item
            cid = cand["candidate_id"]
            oracle_by_cid = blind_results[sid]["oracle_by_cid"]
            review_by_cid = blind_results[sid]["review_by_cid"]
            r_res = run_in_slot(
                r_slot, "reference", cand["graft_arm_code"], out_dir / "post_freeze_reference" / sid / cid, pool, docker_sem=docker_sem
            )
            r_ev, r_align, _ = select_probe_event(r_res)
            if has_missing_build_error(r_res["output_tail"]):
                r_align = "missing_build"
            ref_valid = r_align.startswith("ok")
            d_ev = cand["delivered_graft_ev"]
            obs_diff = not typed_equal(strip_epoch_ms(d_ev), strip_epoch_ms(r_ev)) if ref_valid else None
            ores = ({"verdict": "construct_only", "tokens_total": 0, "valid_contracts": []}
                    if args.construct_only else oracle_by_cid[cid]["oracle"])
            grade = grade_oracle_contracts(
                contracts=ores["valid_contracts"], delivered_ev=d_ev, reference_ev=r_ev,
                ref_valid=ref_valid, verdict=ores["verdict"],
            )
            rev = review_by_cid[cid] if grade["delivered_alarm"] else None
            return {
                "suite": suite_of(sid),
                "case": sid,
                "candidate_id": cid,
                "operator": "stage3_atomic_test",
                "is_stage3": True,
                "ref_valid": ref_valid,
                "obs_diff_deliv_vs_ref": obs_diff,
                "delivered_graft_ev": d_ev,
                "reference_graft_ev": r_ev,
                "delivered_valid": True,
                "delivered_status": cand["align_status"],
                "probe_sha256": hashlib.sha256(cand["graft_arm_code"].encode()).hexdigest(),
                "ref_status": r_align,
                "oracle_verdict": ores["verdict"],
                "oracle_reason": ores.get("reason", ""),
                "oracle_criterion": grade["criterion"],
                **grade,
                **grade_review(grade, rev),
                "oracle_tokens_total": ores["tokens_total"],
                "review_tokens_total": rev["tokens_total"] if rev else 0,
            }

        graded_rows: list[dict[str, Any]] = []
        crit_counts: Counter[str] = Counter()
        if p0_jobs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(p0_jobs), max(1, args.docker_workers))) as exp0:
                for row in exp0.map(_eval_p0_one, p0_jobs):
                    graded_rows.append(row)
                    crit_counts[row["final_criterion"]] += 1
        if ref_jobs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.docker_workers)) as exr:
                for row in exr.map(_eval_ref_one, ref_jobs):
                    graded_rows.append(row)
                    crit_counts[row["final_criterion"]] += 1

        # Optional post-freeze review on `reference` alarms
        reference_review_rows: list[dict[str, Any]] = []
        if args.review_reference and not args.construct_only:
            ref_alarms: list[tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]] = []
            row_by_cid = {r["candidate_id"]: r for r in graded_rows}
            for sid in cases:
                for cand in blind_results[sid]["admitted"]:
                    cid = cand["candidate_id"]
                    gr = row_by_cid.get(cid)
                    if not gr or not gr["ref_valid"] or gr["reference_graft_ev"] is None:
                        continue
                    f_ref = gr["failing_reference"]
                    if f_ref:
                        ref_alarms.append((gr, cand, f_ref))

            def _eval_reference_review_one(item: tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]) -> dict[str, Any]:
                gr, cand, f_ref = item
                sid, cid = gr["case"], gr["candidate_id"]
                cdir = out_dir / "cases" / sid
                b_slot = base_slots[sid]["__base_slot__"]
                slot_dest = str(delivered_slots[sid]["__delivered_slot__"]["files"][0]["destination"])
                base_safe = blind_results[sid]["base_safe_files"]

                cached_ba = blind_results[sid]["base_anchor_by_cid"].get(cid)
                if cached_ba is not None:
                    bev = cached_ba[0]
                    beq = typed_equal(strip_epoch_ms(bev), strip_epoch_ms(gr["reference_graft_ev"])) if bev is not None else None
                else:
                    bev, beq = run_base_anchor(
                        b_slot,
                        cand["graft_arm_code"],
                        gr["reference_graft_ev"],
                        cdir / "base_anchor" / cid,
                        pool,
                        docker_sem=docker_sem,
                    )

                r_read, r_search = make_base_tools(br, b_slot)
                try:
                    rev = run_slim_review(
                        issue_text=tasks[sid]["issue"],
                        base_safe_files=base_safe,
                        test_path=slot_dest,
                        test_code=_cand_raw_code(cand),
                        delivered_ev=gr["reference_graft_ev"],
                        failing_contracts=f_ref,
                        out_dir=cdir / "review_reference" / cid,
                        read_base_lines=r_read,
                        search_base_repo=r_search,
                        chat_turn_fn=_chat_fn,
                        tested_interaction=cand.get("tested_interaction") or "",
                        base_ev=bev,
                        base_equals_new=beq,
                        max_turns=args.review_max_turns,
                    )
                except (json.JSONDecodeError, httpx.HTTPError) as exc:
                    rev = {"decision": "error", "confirmed_index": -1, "reason": f"{type(exc).__name__}: {str(exc)[:200]}", **recorded_usage(cdir / "review_reference" / cid)}
                return {
                    "suite": gr["suite"],
                    "case": sid,
                    "candidate_id": cid,
                    **grade_review(gr, rev, target="reference"),
                    "tokens_total": int(rev.get("tokens_total") or 0),
                }

            if ref_alarms:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(ref_alarms), 12)) as ex_review:
                    reference_review_rows = list(ex_review.map(_eval_reference_review_one, ref_alarms))

    write_json(out_dir / "graded_rows.json", graded_rows)
    if args.review_reference and not args.construct_only:
        write_json(out_dir / "reference_review_rows.json", reference_review_rows)

    construct_stats_by_case = {sid: blind_results[sid]["construct_stats"] for sid in cases}
    summary: dict[str, Any] = {
        "cases_n": len(cases),
        "model": args.model,
        "wall_seconds": round(time.monotonic() - t0, 2),
        "all": summarize_pipeline_rows(graded_rows, construct_stats_by_case, case_ids=cases),
        "by_suite": {
            sn: summarize_pipeline_rows(
                [r for r in graded_rows if r["suite"] == sn],
                construct_stats_by_case,
                case_ids=[sid for sid in cases if suite_of(sid) == sn],
            )
            for sn in ("py10", "holdout13", "dev14")
            if any(suite_of(sid) == sn for sid in cases)
        },
        "final_counts": dict(crit_counts),
    }
    if args.review_reference and not args.construct_only:
        summary["reference_review"] = {
            "reference_alarms": len(reference_review_rows),
            "confirmed_atoms": sum(bool(r["confirmed_contracts"]) for r in reference_review_rows),
            "confirmed_cases": sorted({r["case"] for r in reference_review_rows if r["confirmed_contracts"]}),
            "counts": dict(Counter(r["final_criterion"] for r in reference_review_rows)),
            "tokens_total": sum(r["tokens_total"] for r in reference_review_rows),
        }
    write_json(out_dir / "summary.json", summary)
    print(f"[DONE in {summary['wall_seconds']}s] {json.dumps(summary, ensure_ascii=False)}", flush=True)


if __name__ == "__main__":
    main()
