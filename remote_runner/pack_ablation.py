#!/usr/bin/env python3
"""Local-machine packer & Docker replayer for Scheme A remote LLM batch runs.

Subcommands:
  pack-ext        Pack external unseen-repo planning requests (ext12 / ext30 / ext110)
  unpack-ext      Verify remote responses & materialize external summary + audit_pack
  pack-dev-plan   Pack dev single-pass planning requests (dev8 / dev16 / dev36)
  pack-dev-write  Parse pulled dev plans & capture exact Turn-1 writer tool payloads
  replay-dev      Replay pulled writer responses through local Docker D0 + D/R eval
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import gzip
import hashlib
import json
from pathlib import Path
import re
import threading
import time

from eviweave import grounded, llm
from eviweave.agent_tools import parse_json_reply
from eviweave.agentic_construct import run_agentic_construct
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import consumer_sources
from eviweave.execution import BaseRepoReader
from eviweave.experiment_input import experiment_input, pair_writer_evidence
from experiments.behavioral_masking.construct_budget_20261212.index_checks import clean
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_cross_20261213.inputs import (
    inputs as grounded_inputs,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    differences,
    replay_one,
)
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_joint_20261216.materials import (
    inputs as catalog_inputs,
)
from experiments.behavioral_masking.reverse_facts_ablation_20261216.reverse_facts import (
    V4_EXT_PLANNER_SYSTEM,
    V4_WRITER_PROGRAM,
    build_reverse_facts_packet,
    compact_diff_for_planner,
    ensure_setup_pair_fallback,
)
from experiments.behavioral_masking.reverse_facts_ablation_20261216.run_dev_ablation import (
    CHECKS_DIR,
    DEV8,
    DEV16,
    _build_reverse_planner_prompt,
)
from experiments.behavioral_masking.reverse_facts_ablation_20261216.run_external_ablation import (
    EXT12,
    EXT30,
    PLANNER_SYSTEM,
    _render_diff,
    _render_pairs,
)
from research.v6_host_graft_20261206.case_inputs import (
    ROOT,
    load_blind_case_inputs,
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.evaluation import strip_epoch_ms
from research.v6_host_graft_20261206.exp_runtime import run_in_slot

DEV35 = [c for c in CASES if c not in {"S044", "S062"}]
DELIVERIES_TSV = (
    ROOT / "results/behavioral_masking/20261216_ecgc_boundary_r01/adjudicated/deliveries.tsv"
)


def _payload_sha256(payload: dict) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _write_jsonl_gz(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=6) as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def _read_jsonl_gz(path: Path) -> list[dict]:
    rows = []
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _make_job(job_id: str, payload: dict, meta: dict) -> dict:
    return {
        "job_id": job_id,
        "request_sha256": _payload_sha256(payload),
        "meta": meta,
        "payload": payload,
    }


def _verify_responses(run_dir: Path) -> tuple[dict, dict[str, dict]]:
    manifest = read_json(run_dir / "manifest.json")
    reqs = _read_jsonl_gz(run_dir / "requests.jsonl.gz")
    resps = _read_jsonl_gz(run_dir / "responses.jsonl.gz")
    req_by_id = {r["job_id"]: r for r in reqs}
    resp_by_id = {r["job_id"]: r for r in resps}
    if set(req_by_id) != set(resp_by_id):
        missing = sorted(set(req_by_id) - set(resp_by_id))[:5]
        extra = sorted(set(resp_by_id) - set(req_by_id))[:5]
        raise ValueError(f"job_id mismatch in {run_dir}: missing={missing} extra={extra}")
    for jid, req in req_by_id.items():
        if resp_by_id[jid].get("request_sha256") != req["request_sha256"]:
            raise ValueError(f"request_sha256 mismatch for {jid}")
    return manifest, resp_by_id


def _ext_cohort(name: str) -> list[str]:
    if name == "ext12":
        return EXT12
    if name == "ext30":
        return EXT30
    if name == "ext110":
        with DELIVERIES_TSV.open() as fh:
            return [r["key"] for r in csv.DictReader(fh, delimiter="\t")]
    raise ValueError(f"unknown ext cohort: {name}")


def _dev_cohort(name: str) -> list[str]:
    return {"dev8": DEV8, "dev16": DEV16, "dev35": DEV35}[name]


# ---------------------------------------------------------------------------
# External unseen-repo planning: pack-ext / unpack-ext
# ---------------------------------------------------------------------------

def cmd_pack_ext(args: argparse.Namespace) -> None:
    cohort = _ext_cohort(args.cohort)
    run_dir: Path = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    recs = deliveries()
    jobs = []
    extract_times = {}
    for key in cohort:
        case_meta = recs[key]
        cat_args, _, obs = catalog_inputs(key, True)
        _, programs, _, prior, issue, _ = cat_args
        patch_text = Path(case_meta["patch"]).read_text(errors="replace")
        pairs_struct, pairs_text = _render_pairs(prior, programs)
        t0 = time.monotonic()
        pkt = build_reverse_facts_packet(
            patch_text, cat_args, obs, pairs=pairs_struct, issue_text=issue
        )
        extract_times[key] = round(time.monotonic() - t0, 3)

        for arm in ("control", "reverse_facts"):
            diff_text = (
                compact_diff_for_planner(patch_text)
                if arm == "reverse_facts"
                else _render_diff(patch_text)
            )
            parts = [
                "PUBLIC REQUEST\n" + issue,
                "SUBMITTED IMPLEMENTATION\n" + diff_text,
                "RANKED TRAJECTORY FRAGMENTS\n" + pairs_text,
            ]
            if arm == "reverse_facts" and pkt["text"]:
                parts.append(
                    "REVERSE BEHAVIORAL FACTS (program-extracted from diff + trajectory)\n"
                    + pkt["text"]
                )
            parts.append("PUBLIC REQUEST\n" + issue)
            system_prompt = (
                V4_EXT_PLANNER_SYSTEM
                if arm == "reverse_facts"
                else PLANNER_SYSTEM
            )
            payload = {
                "model": args.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "stream": False,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": redact("\n\n".join(parts))},
                ],
            }
            jobs.append(
                _make_job(
                    f"ext/{arm}/{key}",
                    payload,
                    {
                        "stage": "ext_plan",
                        "arm": arm,
                        "key": key,
                        "task": case_meta["task"],
                        "extract_sec": extract_times[key] if arm == "reverse_facts" else 0.0,
                    },
                )
            )

    req_path = run_dir / "requests.jsonl.gz"
    _write_jsonl_gz(req_path, jobs)
    write_json(
        run_dir / "manifest.json",
        {
            "stage": "ext_plan",
            "cohort_name": args.cohort,
            "cohort": cohort,
            "arms": ["control", "reverse_facts"],
            "default_model": args.model,
            "total_jobs": len(jobs),
            "requests_bytes": req_path.stat().st_size,
        },
    )
    print(
        f"[pack-ext] wrote {len(jobs)} jobs ({req_path.stat().st_size / 1024:.1f} KiB) to {run_dir}"
    )


def cmd_unpack_ext(args: argparse.Namespace) -> None:
    manifest, resp_by_id = _verify_responses(args.run_dir)
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    with DELIVERIES_TSV.open() as fh:
        gt = {r["key"]: r for r in csv.DictReader(fh, delimiter="\t")}

    rows = []
    audit_lines = []
    for idx, key in enumerate(manifest["cohort"], 1):
        g = gt[key]
        audit_lines.append(
            f"================ #{idx:03d} {key} | {g['final']} | {g['language']} | {g['task']} ================"
        )
        audit_lines.append(f"GT failed: {g['failed']}")
        audit_lines.append(f"GT mech:   {g['mechanism']}")
        for arm in manifest["arms"]:
            rec = resp_by_id[f"ext/{arm}/{key}"]
            err = rec.get("error", "")
            selected = []
            if not err and rec.get("response"):
                try:
                    content = rec["response"]["choices"][0]["message"]["content"]
                    parsed = parse_json_reply(content)
                    selected = parsed.get("selected") or []
                    if not isinstance(selected, list) or not selected:
                        err = "empty_selected"
                except Exception as exc:
                    err = f"parse_error: {str(exc)[:140]}"
            dst = out_dir / arm / key
            dst.mkdir(parents=True, exist_ok=True)
            write_json(dst / "selected.json", selected)
            u = rec.get("usage") or {}
            rows.append(
                {
                    "key": key,
                    "task": g["task"],
                    "final": g["final"],
                    "language": g["language"],
                    "arm": arm,
                    "extract_sec": rec["meta"].get("extract_sec", 0.0),
                    "llm_sec": rec.get("elapsed_seconds", 0.0),
                    "n_selected": len(selected),
                    "prompt_tokens": u.get("prompt", 0),
                    "completion_tokens": u.get("completion", 0),
                    "reasoning_tokens": u.get("reasoning", 0),
                    "total_tokens": u.get("total", 0),
                    "error": err,
                }
            )
            audit_lines.append(f"--- {arm} ({len(selected)}) err={err} ---")
            for i, item in enumerate(selected, 1):
                audit_lines.append(
                    f"  [{i}] keep={str(item.get('keep',''))[:95]} | "
                    f"ctrl={str(item.get('control',''))[:80]} | "
                    f"var={str(item.get('variant',''))[:115]} | "
                    f"read={str(item.get('read',''))[:80]}"
                )

    with (out_dir / "runs.tsv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()), delimiter="\t")
        w.writeheader()
        w.writerows(rows)
    (out_dir / "audit_pack.txt").write_text("\n".join(audit_lines) + "\n")

    summary = {}
    for arm in manifest["arms"]:
        sub = [r for r in rows if r["arm"] == arm]
        summary[arm] = {
            "cases": len(sub),
            "ok": sum(1 for r in sub if not r["error"]),
            "avg_extract_sec": round(sum(r["extract_sec"] for r in sub) / len(sub), 3),
            "avg_llm_sec": round(sum(r["llm_sec"] for r in sub) / len(sub), 2),
            "sum_prompt_tokens": sum(r["prompt_tokens"] for r in sub),
            "sum_reasoning_tokens": sum(r["reasoning_tokens"] for r in sub),
            "sum_total_tokens": sum(r["total_tokens"] for r in sub),
            "avg_reasoning_tokens": round(sum(r["reasoning_tokens"] for r in sub) / len(sub), 1),
            "avg_total_tokens": round(sum(r["total_tokens"] for r in sub) / len(sub), 1),
        }
    write_json(out_dir / "summary.json", summary)
    print(json.dumps(summary, indent=2))


# ---------------------------------------------------------------------------
# Dev end-to-end: pack-dev-plan -> pack-dev-write -> replay-dev
# ---------------------------------------------------------------------------

class _CapturedTurn1(Exception):
    def __init__(self, messages: list[dict], tools: list[dict] | None):
        self.messages = messages
        self.tools = tools


def cmd_pack_dev_plan(args: argparse.Namespace) -> None:
    cohort = _dev_cohort(args.cohort)
    run_dir: Path = args.run_dir
    run_dir.mkdir(parents=True, exist_ok=True)
    jobs = []
    with BaseRepoReader() as reader:
        tasks, pairs, _, _ = load_blind_case_inputs(cohort, repo_reader=reader)
    for sid in cohort:
        ev = grounded_inputs(sid, pairs[sid], "grounded_minimal", CHECKS_DIR)
        t0 = time.monotonic()
        cat_args, _, obs = catalog_inputs(sid, False)
        pkt = build_reverse_facts_packet(
            tasks[sid]["submitted_patch"],
            cat_args,
            obs,
            pairs=ev["pairs"],
            issue_text=tasks[sid]["issue"],
        )
        extract_sec = round(time.monotonic() - t0, 3)
        for arm in ("control", "reverse_facts"):
            if arm == "reverse_facts":
                system, body = _build_reverse_planner_prompt(tasks[sid], ev, pkt["text"])
            else:
                system, body = grounded.design_input(tasks[sid], ev)
            payload = {
                "model": args.model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "stream": False,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": redact(body)},
                ],
            }
            jobs.append(
                _make_job(
                    f"dev_plan/{arm}/{sid}",
                    payload,
                    {
                        "stage": "dev_plan",
                        "arm": arm,
                        "case": sid,
                        "extract_sec": extract_sec if arm == "reverse_facts" else 0.0,
                    },
                )
            )

    req_path = run_dir / "requests.jsonl.gz"
    _write_jsonl_gz(req_path, jobs)
    write_json(
        run_dir / "manifest.json",
        {
            "stage": "dev_plan",
            "cohort_name": args.cohort,
            "cohort": cohort,
            "arms": ["control", "reverse_facts"],
            "default_model": args.model,
            "total_jobs": len(jobs),
            "requests_bytes": req_path.stat().st_size,
        },
    )
    print(
        f"[pack-dev-plan] wrote {len(jobs)} jobs ({req_path.stat().st_size / 1024:.1f} KiB) to {run_dir}"
    )


def _parse_dev_selections(plan_run_dir: Path, pairs: dict) -> tuple[dict, dict, dict]:
    manifest, resp_by_id = _verify_responses(plan_run_dir)
    cohort = manifest["cohort"]
    evidences = {
        sid: grounded_inputs(sid, pairs[sid], "grounded_minimal", CHECKS_DIR)
        for sid in cohort
    }
    selections: dict[str, dict[str, list[dict]]] = {"control": {}, "reverse_facts": {}}
    for arm in manifest["arms"]:
        for sid in cohort:
            rec = resp_by_id[f"dev_plan/{arm}/{sid}"]
            ev = evidences[sid]
            if rec.get("http_status") == 200 and rec.get("response"):
                try:
                    content = rec["response"]["choices"][0]["message"]["content"]
                    reply = parse_json_reply(content)
                    if not isinstance(reply.get("selected"), list) or not reply["selected"]:
                        raise ValueError("missing or empty selected")
                    sel = grounded.experiments(reply, ev)
                except Exception as exc:
                    sel = grounded.fixed_experiments(ev)
                    sel.append({"rank": len(sel) + 1, "invalid": f"parse_error: {str(exc)[:140]}"})
            else:
                sel = grounded.fixed_experiments(ev)
                sel.append({"rank": len(sel) + 1, "invalid": rec.get("error", "http_error")})
            selections[arm][sid] = sel
    return manifest, evidences, selections


def _build_writer_focus(sid, item, slot, check_ev, ctx, repo_paths):
    focus = experiment_input(
        ensure_setup_pair_fallback(item, check_ev),
        slot["files"][0]["destination"],
        check_ev,
        ctx,
        repo_paths,
        {},
        by_pair=True,
    )
    return re.sub(
        r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,}\b",
        "[use a synthetic email address]",
        focus,
    )


def cmd_pack_dev_write(args: argparse.Namespace) -> None:
    plan_dir: Path = args.plan_run_dir
    write_dir: Path = args.write_run_dir
    write_dir.mkdir(parents=True, exist_ok=True)
    plan_manifest = read_json(plan_dir / "manifest.json")
    cohort = plan_manifest["cohort"]

    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(cohort, repo_reader=reader)
        manifest, evidences, selections = _parse_dev_selections(plan_dir, pairs)
        repo_paths = {
            sid: reader.paths_at(
                image_id=bases[sid]["__base_slot__"]["checkpoint"]["image_id"],
                head=bases[sid]["__base_slot__"]["checkpoint"]["head"],
            )
            for sid in cohort
        }
        checks_map = {sid: pair_writer_evidence(evidences[sid]) for sid in cohort}

        jobs = []
        for arm in manifest["arms"]:
            for sid in cohort:
                slot = delivered[sid]["__delivered_slot__"]
                base_cp = bases[sid]["__base_slot__"]["checkpoint"]
                cp = {"delivered": slot["checkpoint"], "base": base_cp}
                ctx = consumer_sources(
                    tasks[sid],
                    [q for q in selections[arm][sid] if "invalid" not in q],
                    slot["files"][0]["destination"],
                    lambda ver, p, _cp=cp: clean(
                        reader.read_blob_at(image_id=_cp[ver]["image_id"], head=_cp[ver]["head"], rel_path=p),
                        script=False,
                    ),
                    lambda ver, pat, _cp=cp: reader.search_at(
                        image_id=_cp[ver]["image_id"], head=_cp[ver]["head"], pattern=pat
                    ),
                )
                for item in selections[arm][sid][:10]:
                    if "invalid" in item:
                        continue
                    focus = _build_writer_focus(
                        sid, item, slot, checks_map[sid], ctx, repo_paths[sid]
                    )

                    def _capture_chat(messages, tools, _dir, _tag):
                        raise _CapturedTurn1(messages, tools)

                    t = tasks[sid]
                    try:
                        run_agentic_construct(
                            case_id=sid,
                            issue_text=t["issue"],
                            submitted_patch=t["submitted_patch"],
                            patch_added_files=t["patch_added_files"],
                            pairs=[],
                            delivered_slot=slot,
                            out_dir=Path("/tmp/ew_capture_unused"),
                            read_repo_lines=lambda *_: "",
                            search_repo=lambda *_: "",
                            symbol_exists_in_base=lambda s, _b=base_cp: reader.symbol_exists_at(
                                image_id=_b["image_id"], head=_b["head"], symbol=s
                            ),
                            file_exists_in_base=lambda f, _b=base_cp: reader.file_exists_at(
                                image_id=_b["image_id"], head=_b["head"], rel_path=f
                            ),
                            exec_probe=lambda *_: None,
                            chat_turn_fn=_capture_chat,
                            read_delivered=lambda p, _s=slot: reader.read_blob_at(
                                image_id=_s["checkpoint"]["image_id"],
                                head=_s["checkpoint"]["head"],
                                rel_path=p,
                            ),
                            max_tests=1,
                            max_turns=2,
                            stage1_summary=focus,
                            assignment_rank=item["rank"],
                            binding=None,
                            projected=True,
                            experiment_prompt=(
                                V4_WRITER_PROGRAM
                                if arm == "reverse_facts"
                                else grounded.MINIMAL_PROGRAM
                            ),
                        )
                    except _CapturedTurn1 as cap:
                        redacted_msgs = [
                            {**m, "content": redact(m["content"])}
                            if isinstance(m.get("content"), str)
                            else m
                            for m in cap.messages
                        ]
                        payload = {
                            "model": args.model,
                            "temperature": 0,
                            "stream": False,
                            "messages": redacted_msgs,
                        }
                        if cap.tools:
                            payload["tools"] = cap.tools
                        jobs.append(
                            _make_job(
                                f"dev_write/{arm}/{sid}/slot_{item['rank']:02d}",
                                payload,
                                {
                                    "stage": "dev_write",
                                    "arm": arm,
                                    "case": sid,
                                    "rank": item["rank"],
                                },
                            )
                        )

    req_path = write_dir / "requests.jsonl.gz"
    _write_jsonl_gz(req_path, jobs)
    write_json(
        write_dir / "manifest.json",
        {
            "stage": "dev_write",
            "plan_run_id": plan_dir.name,
            "cohort_name": manifest["cohort_name"],
            "cohort": cohort,
            "arms": manifest["arms"],
            "default_model": args.model,
            "total_jobs": len(jobs),
            "requests_bytes": req_path.stat().st_size,
        },
    )
    print(
        f"[pack-dev-write] wrote {len(jobs)} jobs ({req_path.stat().st_size / 1024:.1f} KiB) to {write_dir}"
    )


def cmd_replay_dev(args: argparse.Namespace) -> None:
    plan_dir: Path = args.plan_run_dir
    write_dir: Path = args.write_run_dir
    out_root: Path = args.out_dir
    out_root.mkdir(parents=True, exist_ok=True)

    _, plan_resps = _verify_responses(plan_dir)
    _, write_resps = _verify_responses(write_dir)
    plan_manifest = read_json(plan_dir / "manifest.json")
    cohort = plan_manifest["cohort"]

    docker_sem = threading.Semaphore(10)
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(cohort, repo_reader=reader)
        manifest, evidences, selections = _parse_dev_selections(plan_dir, pairs)
        history, _ = load_evaluation_context()
        eval_slots = {
            sid: {side: slot_for(sid, side, history) for side in ("delivered", "reference")}
            for sid in cohort
        }
        repo_paths = {
            sid: reader.paths_at(
                image_id=bases[sid]["__base_slot__"]["checkpoint"]["image_id"],
                head=bases[sid]["__base_slot__"]["checkpoint"]["head"],
            )
            for sid in cohort
        }
        checks_map = {sid: pair_writer_evidence(evidences[sid]) for sid in cohort}

        combined = {}
        all_case_rows = []
        for arm in manifest["arms"]:
            arm_dir = out_root / arm
            gen_dir = arm_dir / "gen"
            eval_dir = arm_dir / "eval"
            gen_dir.mkdir(parents=True, exist_ok=True)
            eval_dir.mkdir(parents=True, exist_ok=True)

            contexts = {}
            for sid in cohort:
                slot = delivered[sid]["__delivered_slot__"]
                cp = {
                    "delivered": slot["checkpoint"],
                    "base": bases[sid]["__base_slot__"]["checkpoint"],
                }
                contexts[sid] = consumer_sources(
                    tasks[sid],
                    [q for q in selections[arm][sid] if "invalid" not in q],
                    slot["files"][0]["destination"],
                    lambda ver, p, _cp=cp: clean(
                        reader.read_blob_at(image_id=_cp[ver]["image_id"], head=_cp[ver]["head"], rel_path=p),
                        script=False,
                    ),
                    lambda ver, pat, _cp=cp: reader.search_at(
                        image_id=_cp[ver]["image_id"], head=_cp[ver]["head"], pattern=pat
                    ),
                )

            portfolios = {sid: {} for sid in cohort}

            def _exec_slot(sid: str, item: dict):
                rank = item["rank"]
                dest = gen_dir / "cases" / sid / "agentic_construct" / "exec" / f"slot_{rank:02d}"
                if "invalid" in item:
                    return sid, rank, [], {"plan_error": item["invalid"]}
                jid = f"dev_write/{arm}/{sid}/slot_{rank:02d}"
                rec = write_resps.get(jid)
                if not rec or rec.get("http_status") != 200 or not rec.get("response"):
                    return sid, rank, [], {"remote_error": (rec or {}).get("error", "missing")}

                slot = dict(delivered[sid]["__delivered_slot__"])
                slot["timeout"] = min(60, slot["timeout"])
                base_cp = bases[sid]["__base_slot__"]["checkpoint"]
                snaps = {"base": base_cp, "delivered": slot["checkpoint"]}
                focus = _build_writer_focus(
                    sid, item, slot, checks_map[sid], contexts[sid], repo_paths[sid]
                )
                turn_count = {"n": 0}

                def _replay_chat(messages, tools, directory, tag):
                    turn_count["n"] += 1
                    if turn_count["n"] == 1:
                        write_json(Path(directory) / f"{tag}_response.json", rec["response"])
                        return rec["response"]
                    raise RuntimeError("remote_turn1_only_static_reject")

                t = tasks[sid]
                try:
                    admitted, _, stats = run_agentic_construct(
                        case_id=sid,
                        issue_text=t["issue"],
                        submitted_patch=t["submitted_patch"],
                        patch_added_files=t["patch_added_files"],
                        pairs=[],
                        delivered_slot=slot,
                        out_dir=dest,
                        read_repo_lines=lambda v, p, a, b, _sn=snaps: reader.read_lines_at(
                            image_id=_sn[v]["image_id"], head=_sn[v]["head"], rel_path=p, start_line=a, end_line=b
                        ),
                        search_repo=lambda v, pat, pref, _sn=snaps: reader.search_at(
                            image_id=_sn[v]["image_id"], head=_sn[v]["head"], pattern=pat, path_prefix=pref
                        ),
                        symbol_exists_in_base=lambda s, _b=base_cp: reader.symbol_exists_at(
                            image_id=_b["image_id"], head=_b["head"], symbol=s
                        ),
                        file_exists_in_base=lambda f, _b=base_cp: reader.file_exists_at(
                            image_id=_b["image_id"], head=_b["head"], rel_path=f
                        ),
                        exec_probe=lambda _cid, code, p, _sl=slot: run_in_slot(
                            _sl, "delivered", code, p, None, docker_sem=docker_sem
                        ),
                        chat_turn_fn=_replay_chat,
                        read_delivered=lambda p, _sl=slot: reader.read_blob_at(
                            image_id=_sl["checkpoint"]["image_id"],
                            head=_sl["checkpoint"]["head"],
                            rel_path=p,
                        ),
                        max_tests=1,
                        max_turns=2,
                        stage1_summary=focus,
                        assignment_rank=rank,
                        binding=None,
                        projected=True,
                        experiment_prompt=(
                            V4_WRITER_PROGRAM
                            if arm == "reverse_facts"
                            else grounded.MINIMAL_PROGRAM
                        ),
                    )
                    for r in admitted:
                        r["slot_rank"] = rank
                        r["exec_dir"] = f"{dest.name}/exec/{r['exec_dir']}"
                except RuntimeError as exc:
                    admitted, stats = [], {"error": str(exc)}
                return sid, rank, admitted, stats

            slot_jobs = [(sid, item) for sid in cohort for item in selections[arm][sid][:10]]
            with ThreadPoolExecutor(max_workers=10) as pool:
                for sid, rank, admitted, stats in pool.map(lambda x: _exec_slot(*x), slot_jobs):
                    portfolios[sid][rank] = (admitted, stats)

            for sid in cohort:
                probes = []
                for rank in sorted(portfolios[sid]):
                    probes.extend(portfolios[sid][rank][0])
                write_json(gen_dir / "cases" / sid / "frozen.json", {"case": sid, "arm": arm, "probes": probes})
                write_json(gen_dir / "cases" / sid / "agentic_construct/selection.json", selections[arm][sid])

            replay_jobs = []
            for sid in cohort:
                root_case = gen_dir / "cases" / sid
                probes = read_json(root_case / "frozen.json")["probes"]
                out_case = eval_dir / "cases" / sid
                out_case.mkdir(parents=True, exist_ok=True)
                for rank, probe in enumerate(probes, 1):
                    replay_jobs.append((sid, root_case, out_case, rank, probe))

            replay_rows = []
            with ThreadPoolExecutor(max_workers=12) as pool:
                futs = [
                    pool.submit(replay_one, root_case, out_case, eval_slots[sid], rank, probe)
                    for sid, root_case, out_case, rank, probe in replay_jobs
                ]
                for fut in as_completed(futs):
                    replay_rows.append(fut.result())
            replay_rows.sort(key=lambda r: (cohort.index(r["case"]), r["construct_rank"]))
            write_json(eval_dir / "replay_summary.json", replay_rows)

            case_stats = []
            pack_lines = [f"# {arm} — D-vs-R Diff Adjudication Pack\n"]
            for sid in cohort:
                p_rec = plan_resps[f"dev_plan/{arm}/{sid}"]
                pu = p_rec.get("usage") or {}
                w_recs = [
                    r for r in write_resps.values()
                    if r["meta"].get("arm") == arm and r["meta"].get("case") == sid
                ]
                sub_rows = [r for r in replay_rows if r["case"] == sid]
                dr_diff = [r for r in sub_rows if r["obs_diff_deliv_vs_ref"] is True]
                repro_diff = [r for r in dr_diff if r["reproduced_delivered"] is True]
                case_stats.append(
                    {
                        "case": sid,
                        "arm": arm,
                        "admitted": len(sub_rows),
                        "dr_diff_probes": len(dr_diff),
                        "stable_dr_diff_probes": len(repro_diff),
                        "plan_sec": p_rec.get("elapsed_seconds", 0.0),
                        "plan_reasoning": pu.get("reasoning", 0),
                        "plan_total": pu.get("total", 0),
                        "writer_calls": len(w_recs),
                        "writer_reasoning": sum((r.get("usage") or {}).get("reasoning", 0) for r in w_recs),
                        "writer_total": sum((r.get("usage") or {}).get("total", 0) for r in w_recs),
                    }
                )
                sel_by_rank = {s["rank"]: s for s in selections[arm][sid]}
                pack_lines.append(f"## {sid} ({len(dr_diff)} D!=R probes)\n")
                for r in dr_diff:
                    obs = read_json(eval_dir / "cases" / sid / f"{r['construct_rank']:02d}/observation.json")
                    diffs = list(
                        differences(
                            strip_epoch_ms(obs["delivered_graft_ev"]),
                            strip_epoch_ms(obs["reference_graft_ev"]),
                        )
                    )[:12]
                    slot_rank = int(r["exec_dir"].split("/")[0].replace("slot_", ""))
                    pitem = sel_by_rank.get(slot_rank, {})
                    pack_lines.append(
                        f"### {sid} probe #{r['construct_rank']:02d} (slot {slot_rank:02d}, repro={r['reproduced_delivered']})\n"
                        f"- Plan keep: {pitem.get('contrast', '')}\n"
                        f"- Plan change: {pitem.get('change', '')}\n"
                        f"- Plan read: {pitem.get('read', '')}\n"
                        f"- D vs R diffs:\n" + "\n".join(f"  - {d}" for d in diffs) + "\n"
                    )
            (arm_dir / "adjudication_pack.md").write_text("\n".join(pack_lines))
            all_case_rows.extend(case_stats)
            combined[arm] = {
                "cases": len(cohort),
                "admitted_total": sum(c["admitted"] for c in case_stats),
                "cases_with_dr_diff": sum(1 for c in case_stats if c["dr_diff_probes"] > 0),
                "plan_tokens": sum(c["plan_total"] for c in case_stats),
                "plan_reasoning": sum(c["plan_reasoning"] for c in case_stats),
                "writer_tokens": sum(c["writer_total"] for c in case_stats),
                "writer_reasoning": sum(c["writer_reasoning"] for c in case_stats),
            }
            write_json(arm_dir / "summary.json", {"summary": combined[arm], "per_case": case_stats})

    write_json(out_root / "summary.json", combined)
    with (out_root / "comparison.tsv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(all_case_rows[0].keys()), delimiter="\t")
        w.writeheader()
        w.writerows(all_case_rows)
    print(json.dumps(combined, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pack-ext")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--cohort", choices=("ext12", "ext30", "ext110"), default="ext110")
    p.add_argument("--model", default="deepseek-v4.1-flash")
    p.set_defaults(func=cmd_pack_ext)

    p = sub.add_parser("unpack-ext")
    p.add_argument("run_dir", type=Path)
    p.add_argument("out_dir", type=Path)
    p.set_defaults(func=cmd_unpack_ext)

    p = sub.add_parser("pack-dev-plan")
    p.add_argument("run_dir", type=Path)
    p.add_argument("--cohort", choices=("dev8", "dev16", "dev35"), default="dev35")
    p.add_argument("--model", default="deepseek-v4.1-flash")
    p.set_defaults(func=cmd_pack_dev_plan)

    p = sub.add_parser("pack-dev-write")
    p.add_argument("plan_run_dir", type=Path)
    p.add_argument("write_run_dir", type=Path)
    p.add_argument("--model", default="deepseek-v4.1-flash")
    p.set_defaults(func=cmd_pack_dev_write)

    p = sub.add_parser("replay-dev")
    p.add_argument("plan_run_dir", type=Path)
    p.add_argument("write_run_dir", type=Path)
    p.add_argument("out_dir", type=Path)
    p.set_defaults(func=cmd_replay_dev)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
