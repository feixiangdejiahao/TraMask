"""Blind case input loaders and frozen-construct cohort loaders for downstream experiments."""

from __future__ import annotations

import concurrent.futures
import copy
import glob
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from eviweave.artifacts import read_json
from eviweave.contracts import typed_equal
from eviweave.execution import BaseRepoReader
from eviweave.probe import extract_patch_added_files, select_probe_event
from research.v6_host_graft_20261206.evaluation import strip_epoch_ms
from research.v6_host_graft_20261206.exp_runtime import read_slot_result
from research.v6_host_graft_20261206.p0_regression import has_missing_build_error

ROOT = Path(__file__).resolve().parents[2]
RESULTS_BM = ROOT / "results" / "behavioral_masking"
FRAGMENTS = RESULTS_BM / "20261026_fragment_reuse_n88_r01"
ORIGINAL = RESULTS_BM / "20261120_oracle_cohort_n88_r01"
UNIFIED = RESULTS_BM / "20261120_oracle_unified_n77_r01"
INDEX = RESULTS_BM / "20261121_paired_archived_assessment_n88_r01"
ARCHIVE = RESULTS_BM / "20261125_connection_first_n24_r01"

DEFAULT_CASES = ["S015", "S019", "S054", "S064", "S085"]
SUITE_PY10 = ["S007", "S013", "S018", "S029", "S030", "S032", "S045", "S051", "S062", "S067"]
SUITE_HOLDOUT13 = ["S004", "S034", "S037", "S038", "S040", "S041", "S043", "S044", "S047", "S071", "S072", "S082", "S083"]
SUITE_DEV14 = ["S005", "S006", "S014", "S015", "S019", "S020", "S042", "S046", "S054", "S064", "S066", "S070", "S081", "S085"]

DEFAULT_V110_SUITES = [
    ("py10", RESULTS_BM / "20261210_v110_agentic_construct_py10_xmcp_dsflash_r01"),
    ("holdout13", RESULTS_BM / "20261210_v110_agentic_construct_holdout13_xmcp_dsflash_r01"),
    ("dev14", RESULTS_BM / "20261210_v110_agentic_construct_dev14_xmcp_dsflash_r01"),
]


def suite_of(sid: str) -> str:
    if sid in SUITE_PY10:
        return "py10"
    if sid in SUITE_HOLDOUT13:
        return "holdout13"
    if sid in SUITE_DEV14:
        return "dev14"
    return "custom"


def upstream_pair_file(case: str, rank: int) -> Path:
    cohort = ORIGINAL / "model_inputs" / case / f"rank_{rank:02}.json"
    if cohort.is_file():
        return cohort
    return UNIFIED / "cases" / case / f"rank_{rank:02}/unified/input.json"


def _native_plan(row: dict[str, Any], side: str) -> dict[str, Any]:
    run = row["runs"][0][side]
    parent = (ROOT / (run["assessment"] if "assessment" in run else run["native_receipt"])).parent
    return read_json(parent / "plan.json")


def slot_for(case: str, side: str, hist_by_case: dict[str, Any]) -> dict[str, Any]:
    slot_path = ARCHIVE / "slots" / f"{case}.json"
    if slot_path.is_file():
        return read_json(slot_path)[side]
    return _native_plan(hist_by_case[case], side)


def load_delivered_only_context(selected_cases: list[str]) -> dict[str, Any]:
    """Project the delivered slot from historical metadata containing both sides."""
    hist_by_case = {r["case"]: r for r in read_json(INDEX / "exact_replay_native.json")}
    return {
        sid: {"__delivered_slot__": copy.deepcopy(slot_for(sid, "delivered", hist_by_case))}
        for sid in selected_cases
    }


def load_evaluation_context() -> tuple[dict[str, Any], dict[str, Any]]:
    """Open evaluation history & case metadata ONLY after the blind portfolio is frozen."""
    hist_by_case = {r["case"]: r for r in read_json(INDEX / "exact_replay_native.json")}
    cases_by_sid = {c["screen_id"]: c for c in read_json(FRAGMENTS / "cases.json")["cases"]}
    return hist_by_case, cases_by_sid


def _infer_runner(command: str) -> str:
    cmd = (command or "").lower()
    for name in ("pytest", "vitest", "jest", "mocha", "ava"):
        if name in cmd:
            return name
    return "unknown"


def load_blind_case_inputs(
    cases: list[str],
    *,
    repo_reader: BaseRepoReader | None = None,
    need_submitted_patch: bool = True,
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]], dict[str, Any], dict[str, Any]]:
    """Load strictly blind inputs (`issue`, optional `submitted_patch`, upstream A/B, delivered & base slots)."""
    delivered_slots = load_delivered_only_context(cases)
    cases_by_sid = {c["screen_id"]: c for c in read_json(FRAGMENTS / "cases.json")["cases"]}
    base_slots: dict[str, Any] = {}
    tasks: dict[str, Any] = {}
    pairs_by_case: dict[str, list[dict[str, Any]]] = {}
    missing_patch_jobs: list[tuple[str, dict[str, Any], str, str]] = []

    for sid in cases:
        d_slot = delivered_slots[sid]["__delivered_slot__"]
        dest = d_slot["files"][0]["destination"]
        runner = _infer_runner(d_slot["command"])
        cmeta = cases_by_sid.get(sid) or {}
        if cmeta.get("image") and cmeta.get("base_commit"):
            base_slots[sid] = {
                "__base_slot__": {
                    "checkpoint": {"image_id": cmeta["image"], "head": cmeta["base_commit"]},
                    "command": d_slot["command"],
                    "workdir": d_slot["workdir"],
                    "env": dict(d_slot["env"]),
                    "timeout": d_slot["timeout"],
                    "build_commands": list(d_slot["build_commands"]),
                    "files": [{"destination": dest}],
                }
            }
        case_pairs: list[dict[str, Any]] = []
        issue_text = ""
        td_raw = cmeta.get("task_directory")
        if td_raw:
            td_path = Path(td_raw)
            if "DEEPSWE_TASKS" in os.environ:
                td_path = Path(os.environ["DEEPSWE_TASKS"]) / td_path.name
            for fn in ("instruction.md", "prompt.md", "issue.md", "problem_statement.txt"):
                fp = td_path / fn
                if fp.is_file():
                    issue_text = fp.read_text(encoding="utf-8", errors="replace").strip()
                    break
        submitted_patch = ""
        for rk in range(1, 11):
            pfile = upstream_pair_file(sid, rk)
            if not pfile.is_file():
                continue
            raw = read_json(pfile)
            if not issue_text:
                issue_text = raw.get("issue") or ""
            if not need_submitted_patch:
                break
            submitted_patch = raw.get("submitted_patch") or submitted_patch
            case_pairs.append({
                "uid": f"{sid}-P{rk:02d}",
                "case": sid,
                "rank": rk,
                "A": raw.get("A") or {},
                "B": raw.get("B") or {},
                **({"input_scope": raw["input_scope"]} if "input_scope" in raw else {}),
                "plan": raw.get("plan") or {},
                "code_connections": raw.get("code_connections") or [],
            })
        if need_submitted_patch and not submitted_patch.strip() and cmeta.get("base_commit"):
            d_ckpt = d_slot.get("checkpoint") or {}
            img_id = d_ckpt.get("image_id")
            base_c = cmeta.get("base_commit")
            if img_id and base_c:
                missing_patch_jobs.append((sid, d_ckpt, str(base_c), str(d_slot.get("workdir") or "/app")))
        tasks[sid] = {
            "case": sid,
            "issue": issue_text,
            "submitted_patch": submitted_patch if need_submitted_patch else "",
            "patch_added_files": extract_patch_added_files(submitted_patch) if need_submitted_patch else set(),
            "destination": dest,
            "runner": runner,
        }
        pairs_by_case[sid] = case_pairs

    if need_submitted_patch and missing_patch_jobs:
        def _fetch_patch(job: tuple[str, dict[str, Any], str, str]) -> tuple[str, str]:
            sid_j, d_ckpt_j, base_c_j, workdir_j = job
            if repo_reader is not None:
                return sid_j, repo_reader.git_diff(d_ckpt_j, base_c_j, workdir=workdir_j)
            pr = subprocess.run(
                [
                    "docker", "run", "--rm", "--network", "none", "--entrypoint", "git",
                    str(d_ckpt_j["image_id"]), "-c", f"safe.directory={workdir_j}", "-C", workdir_j,
                    "diff", "--no-ext-diff", base_c_j, str(d_ckpt_j.get("head") or "HEAD"),
                ],
                capture_output=True,
                text=True,
                timeout=30, check=True,
            )
            return sid_j, pr.stdout

        if len(missing_patch_jobs) == 1:
            results = [_fetch_patch(missing_patch_jobs[0])]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(missing_patch_jobs), 8)) as diff_ex:
                results = list(diff_ex.map(_fetch_patch, missing_patch_jobs))
        for sid_j, diff_txt in results:
            if diff_txt:
                tasks[sid_j]["submitted_patch"] = diff_txt
                tasks[sid_j]["patch_added_files"] = extract_patch_added_files(diff_txt)

    return tasks, pairs_by_case, delivered_slots, base_slots


# ---------------------------------------------------------------------------
# Frozen v11 Construct Artifact Loaders (for Offline Oracle / Review Replays)
# ---------------------------------------------------------------------------

def extract_s3_probe_specs(case_dir: Path, sid: str) -> dict[str, dict[str, str]]:
    """Recover clean `(test_code, tested_interaction, obs_schema, target_clause)` for each admitted Stage-3 probe."""
    dc_path = case_dir / "agentic_construct" / "discovered_context.json"
    if dc_path.is_file():
        dc = read_json(dc_path)
        if isinstance(dc.get("admitted_specs"), dict) and dc["admitted_specs"]:
            return dc["admitted_specs"]

    specs: dict[str, dict[str, str]] = {}
    agent_dir = case_dir / "agentic_construct" / "agent"
    seq = 0
    for tf in sorted(glob.glob(str(agent_dir / "turn_*_response.json"))):
        raw = read_json(Path(tf))
        msg = (raw.get("choices") or [{}])[0].get("message") or {}
        for tc in msg.get("tool_calls") or []:
            if (tc.get("function") or {}).get("name") != "run_probe_test":
                continue
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                continue
            raw_tid = str(args.get("test_id") or "")
            tid = re.sub(r"[^A-Za-z0-9_]+", "_", raw_tid).strip("_")[:28]
            seq += 1
            if not tid:
                tid = f"p{seq}"
            cid = f"{sid}-S3_{tid}"
            imp = str(args.get("imports") or "").strip()
            body = str(args.get("body") or "").strip()
            code = (imp + "\n\n" + body).strip() if imp else body
            cand_execs = sorted(glob.glob(str(case_dir / "agentic_construct" / "exec" / f"*_{cid}" / "probe_run.txt")))
            if cid in specs and cand_execs:
                last_probe = Path(cand_execs[-1]).read_text(errors="replace")
                first_body_line = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
                if first_body_line and first_body_line not in last_probe:
                    continue
            specs[cid] = {
                "test_code": code,
                "tested_interaction": str(args.get("tested_interaction") or ""),
                "obs_schema": str(args.get("obs_schema") or ""),
                "target_clause": str(args.get("target_clause") or ""),
            }
    return specs


def frozen_identity(job):
    """Bind the exact script, both observations, execution validity and case to a replay."""
    payload = json.dumps(job, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def collect_frozen_candidates(construct_dir: Path):
    """Load the actual frozen portfolio in admission order, including cases without probes."""
    frozen = read_json(construct_dir / "frozen_portfolio.json")
    rows = read_json(construct_dir / "graded_rows.json")
    index = {(r["case"], r["candidate_id"]): r for r in rows}
    if len(index) != len(rows):
        raise ValueError("Duplicate graded probe identity")
    jobs = []
    for sid in frozen["cases"]:
        entry = frozen["per_case"][sid]
        if "p0_base_regression" in entry:
            p0 = entry["p0_base_regression"]
            row = index.pop((sid, p0["candidate_id"]))
            if row["operator"] != "base_regression" or row["host_path"] != p0["host_path"] or entry["admitted_ids"]:
                raise ValueError(f"Inconsistent P0 identity for {sid}")
            jobs.append({**row, "construct_rank": 0, "criterion": row["final_criterion"]})
            continue
        if not entry["admitted_ids"]:
            continue
        root = construct_dir / "cases" / sid / "agentic_construct"
        specs = read_json(root / "discovered_context.json")["admitted_specs"]
        for rank, cid in enumerate(entry["admitted_ids"], 1):
            row = index.pop((sid, cid))
            spec = specs[cid]
            reference = construct_dir / "post_freeze_reference" / sid / cid / "probe_run.txt"
            wrapped = reference.read_bytes()
            # v12.1 did not record exec_dir. Only an exact, unique script match can bind a retry.
            exec_root = root / "exec"
            if "exec_dir" in spec:
                candidates = [exec_root / spec["exec_dir"] / "probe_run.txt"]
            else:
                candidates = exec_root.glob(f"*_{cid}/probe_run.txt")
            matches = [p for p in candidates if p.read_bytes() == wrapped]
            if len(matches) != 1:
                raise ValueError(f"{sid}/{cid}: {len(matches)} matching delivered executions")
            job = {k: row[k] for k in (
                "suite", "case", "candidate_id", "operator", "is_stage3", "ref_valid",
                "obs_diff_deliv_vs_ref", "delivered_graft_ev", "reference_graft_ev",
            )}
            job.update(
                construct_rank=rank, test_code=spec["test_code"], tested_interaction=spec["tested_interaction"],
                base_safe_files=entry["base_safe_files"], wrapped_code=wrapped.decode(),
                exec_dir=matches[0].parent.name, probe_sha256=hashlib.sha256(wrapped).hexdigest(),
            )
            for side, path in (("delivered", matches[0]), ("reference", reference)):
                receipt = read_json(path.parent / f"native_{side}" / "result.json")
                native = read_slot_result(receipt)
                event, reason, _ = select_probe_event(native)
                if not typed_equal(event, row[side + "_graft_ev"]):
                    raise ValueError(f"{cid} {side} event does not belong to recorded execution")
                if has_missing_build_error(native["output_tail"]):
                    reason = "missing_build"
                prefix = "ref" if side == "reference" else "delivered"
                job[prefix + "_status"] = reason
                job[prefix + "_valid"] = reason.startswith("ok")
            job["obs_diff_deliv_vs_ref"] = (
                not typed_equal(strip_epoch_ms(job["delivered_graft_ev"]), strip_epoch_ms(job["reference_graft_ev"]))
                if job["delivered_valid"] and job["ref_valid"] else None
            )
            job["frozen_id"] = frozen_identity(job)
            jobs.append(job)
    if index:
        raise ValueError(f"Unbound graded probes: {list(index)}")
    return frozen, jobs
