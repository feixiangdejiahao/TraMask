"""Tier 1 Minimal Ablation: End-to-End Docker Execution + Delivered vs Reference Replay.

Runs 8 pre-registered stratified dev cases (4 G06-miss + 4 G06-hit across
Python, JS, TS) under identical fixed budget (ds/deepseek-flash, temperature=0,
Top-10 slots, max 2 writer turns, 1 native execution per slot):

  - Arm A (control): Exact grounded_minimal single-pass planner + per-slot writers
  - Arm B (reverse_facts): Exact same planner/writer/materials, replacing the
    untargeted STATIC LOCATIONS dump with pure-program REVERSE BEHAVIORAL FACTS
    (patch-side decisions/defaults/early-exits + diff-anchored reverse
    consumption chains + JointConditions split-observed gaps).

Replays all frozen admitted probes on isolated Delivered (D) and Reference (R)
Docker snapshots and outputs full receipts, token/latency accounting, and
concrete D-vs-R differences for strict same-cause adjudication.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import re
import sys
import threading
import time

import httpx

from eviweave import grounded, llm
from eviweave.agentic_construct import run_agentic_construct, split_prod_patch_by_file
from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import consumer_sources
from eviweave.execution import BaseRepoReader
from eviweave.experiment_input import experiment_input, pair_writer_evidence
from eviweave.grounded_uses import uses as render_grounded_uses
from experiments.behavioral_masking.construct_budget_20261212.index_checks import clean
from experiments.behavioral_masking.construct_cross_20261213.inputs import inputs as grounded_inputs
from experiments.behavioral_masking.construct_projection_20261212.disclosure import redact
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    differences,
    replay_one,
)
from experiments.behavioral_masking.construct_projection_20261212.run import send
from experiments.behavioral_masking.ecgc_joint_20261216.materials import (
    inputs as catalog_inputs,
)
from experiments.behavioral_masking.reverse_facts_ablation_20261216.reverse_facts import (
    DEV_PAIR_ANCHOR_ADDENDUM,
    V4_DEV_PLANNER_ADDENDUM,
    V4_WRITER_PROGRAM,
    build_reverse_facts_packet,
    compact_diff_for_planner,
    ensure_setup_pair_fallback,
)
from research.v6_host_graft_20261206.case_inputs import (
    ROOT,
    load_blind_case_inputs,
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.evaluation import strip_epoch_ms
from research.v6_host_graft_20261206.exp_runtime import run_in_slot

# Pre-registered 8 and 16 stratified dev cases (50% G06 misses + 50% G06 hits; Py/JS/TS)
DEV8 = ["S032", "S038", "S040", "S070", "S006", "S007", "S029", "S042"]
DEV16 = DEV8 + ["S041", "S043", "S051", "S064", "S004", "S015", "S046", "S082"]
CHECKS_DIR = ROOT / "results/behavioral_masking/20261213_history_n37_r01"


def _build_reverse_planner_prompt(task: dict, evidence: dict, reverse_facts_text: str) -> tuple[str, str]:
    """Same MINIMAL_DESIGN prompt & intact materials as control, pairing compact diff with REVERSE BEHAVIORAL FACTS."""
    count = 10 - len(evidence["changes"])
    instruction = (
        grounded.MINIMAL_DESIGN
        + V4_DEV_PLANNER_ADDENDUM
        + DEV_PAIR_ANCHOR_ADDENDUM
        + f" Return exactly {count} new experiments in priority order."
    )
    request = "PUBLIC REQUEST\n" + task["issue"]
    change = compact_diff_for_planner(task["submitted_patch"])
    parts = [request, "SUBMITTED IMPLEMENTATION (compacted)\n" + change]
    if evidence["check_blocks"]:
        parts.append(
            "PRIOR CHECK EDITS (optional, batch status does not prove this call)\n"
            + "\n\n".join(
                f"C{i} {b}" for i, b in enumerate(evidence["check_blocks"], 1)
            )
        )
    parts.append(
        "RANKED USES\n" + render_grounded_uses(evidence["pairs"], evidence["relations"])
    )
    if reverse_facts_text:
        parts.append(
            "REVERSE BEHAVIORAL FACTS (program-extracted from diff + trajectory)\n"
            + reverse_facts_text
        )
    if evidence["changes"]:
        parts.append(
            "ALREADY ALLOCATED, DO NOT REPEAT\n"
            + "\n".join(f"P{n} {c}" for n, c in evidence["changes"].items())
        )
    parts.append(request)
    return instruction, "\n\n".join(parts)


def _sum_usage(paths: list[Path]) -> dict:
    totals = {"prompt": 0, "completion": 0, "reasoning": 0, "total": 0, "calls": 0}
    for p in paths:
        if not p.exists():
            continue
        raw = json.loads(p.read_text())
        u = raw.get("usage") or {}
        details = u.get("completion_tokens_details") or {}
        totals["prompt"] += u.get("prompt_tokens", 0)
        totals["completion"] += u.get("completion_tokens", 0)
        totals["reasoning"] += details.get("reasoning_tokens", 0)
        totals["total"] += u.get("total_tokens", 0)
        totals["calls"] += 1
    return totals


def run_arm(
    arm: str,
    cohort: list[str],
    out_root: Path,
    tasks: dict,
    pairs: dict,
    delivered: dict,
    bases: dict,
    paths: dict,
    eval_slots: dict,
    base_evidences: dict,
    reverse_packets: dict,
    reader: BaseRepoReader,
) -> dict:
    arm_dir = out_root / arm
    plan_dir = arm_dir / "plan"
    gen_dir = arm_dir / "gen"
    eval_dir = arm_dir / "eval"
    plan_dir.mkdir(parents=True, exist_ok=True)
    gen_dir.mkdir(parents=True, exist_ok=True)
    eval_dir.mkdir(parents=True, exist_ok=True)

    docker_sem = threading.Semaphore(10)
    llm_sem = threading.Semaphore(10)
    t_arm_start = time.monotonic()

    # Step 1: Planning (1 LLM call per case)
    selections = {}
    plan_times = {}

    def plan_one(sid: str):
        t0 = time.monotonic()
        ev = base_evidences[sid]
        dst = plan_dir / "cases" / sid
        dst.mkdir(parents=True, exist_ok=True)
        write_json(dst / "evidence.json", ev)
        if arm == "reverse_facts":
            pkt = reverse_packets[sid]
            write_json(dst / "reverse_facts.json", pkt)
            system, body = _build_reverse_planner_prompt(tasks[sid], ev, pkt["text"])
        else:
            system, body = grounded.design_input(tasks[sid], ev)
        with llm_sem:
            try:
                reply = llm.complete(
                    system,
                    redact(body),
                    dst / "design",
                    root=ROOT,
                    model=llm.MODEL,
                    timeout=420,
                )
                if not isinstance(reply.get("selected"), list) or not reply["selected"]:
                    raise ValueError("missing or empty selected")
                sel = grounded.experiments(reply, ev)
            except Exception as exc:
                sel = grounded.fixed_experiments(ev)
                sel.append({"rank": len(sel) + 1, "invalid": f"{type(exc).__name__}: {str(exc)[:160]}"})
        write_json(dst / "selection.json", sel)
        dt = round(time.monotonic() - t0, 2)
        print(f"[{arm}] planned {sid} slots={len(sel)} sec={dt}", flush=True)
        return sid, sel, dt

    with ThreadPoolExecutor(max_workers=8) as pool:
        for sid, sel, dt in pool.map(plan_one, cohort):
            selections[sid] = sel
            plan_times[sid] = dt

    # Step 2: Prepare writer contexts (BaseRepoReader)
    checks_map = {sid: pair_writer_evidence(base_evidences[sid]) for sid in cohort}
    contexts = {}

    def build_ctx(sid: str):
        slot = delivered[sid]["__delivered_slot__"]
        cp = {
            "delivered": slot["checkpoint"],
            "base": bases[sid]["__base_slot__"]["checkpoint"],
        }

        def contents(version, path):
            src = reader.read_blob_at(
                image_id=cp[version]["image_id"], head=cp[version]["head"], rel_path=path
            )
            return clean(src, script=False)

        def lookup(version, pattern):
            return reader.search_at(
                image_id=cp[version]["image_id"], head=cp[version]["head"], pattern=pattern
            )

        return sid, consumer_sources(
            tasks[sid],
            [q for q in selections[sid] if "invalid" not in q],
            slot["files"][0]["destination"],
            contents,
            lookup,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        for sid, ctx in pool.map(build_ctx, cohort):
            contexts[sid] = ctx

    # Step 3: Per-slot Writers + Real Docker D0 Execution
    portfolios = {sid: {} for sid in cohort}

    def chat_guarded(messages, tools, directory, tag):
        with llm_sem:
            return send(messages, tools, directory, tag, model=llm.MODEL)

    def construct_slot(sid: str, item: dict):
        dest = (
            gen_dir
            / "cases"
            / sid
            / "agentic_construct"
            / "exec"
            / f"slot_{item['rank']:02d}"
        )
        if "invalid" in item:
            write_json(dest / "discovered_context.json", {"case": sid, "plan_error": item["invalid"]})
            return sid, item["rank"], [], {"plan_error": item["invalid"]}
        slot = dict(delivered[sid]["__delivered_slot__"])
        slot["timeout"] = min(60, slot["timeout"])
        base_cp = bases[sid]["__base_slot__"]["checkpoint"]
        snaps = {"base": base_cp, "delivered": slot["checkpoint"]}

        def read_fn(version, path, first, last):
            cp = snaps[version]
            return reader.read_lines_at(
                image_id=cp["image_id"], head=cp["head"], rel_path=path, start_line=first, end_line=last
            )

        def search_fn(version, pattern, prefix):
            cp = snaps[version]
            return reader.search_at(
                image_id=cp["image_id"], head=cp["head"], pattern=pattern, path_prefix=prefix
            )

        focus = experiment_input(
            ensure_setup_pair_fallback(item, checks_map[sid]),
            slot["files"][0]["destination"],
            checks_map[sid],
            contexts[sid],
            paths[sid],
            {},
            by_pair=True,
        )
        focus = re.sub(
            r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,}\b",
            "[use a synthetic email address]",
            focus,
        )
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
                read_repo_lines=read_fn,
                search_repo=search_fn,
                symbol_exists_in_base=lambda s: reader.symbol_exists_at(
                    image_id=base_cp["image_id"], head=base_cp["head"], symbol=s
                ),
                file_exists_in_base=lambda f: reader.file_exists_at(
                    image_id=base_cp["image_id"], head=base_cp["head"], rel_path=f
                ),
                exec_probe=lambda _cid, code, p: run_in_slot(
                    slot, "delivered", code, p, None, docker_sem=docker_sem
                ),
                chat_turn_fn=chat_guarded,
                read_delivered=lambda path: reader.read_blob_at(
                    image_id=slot["checkpoint"]["image_id"],
                    head=slot["checkpoint"]["head"],
                    rel_path=path,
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
            for r in admitted:
                r["slot_rank"] = item["rank"]
                r["exec_dir"] = f"{dest.name}/exec/{r['exec_dir']}"
        except (httpx.HTTPError, json.JSONDecodeError, ValueError) as exc:
            admitted, stats = [], {"error": f"{type(exc).__name__}: {str(exc)[:160]}"}
            write_json(dest / "error.json", stats)
        return sid, item["rank"], admitted, stats

    slot_jobs = [
        (sid, item) for sid in cohort for item in selections[sid][:10]
    ]
    done_cnt = 0
    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(construct_slot, sid, item) for sid, item in slot_jobs]
        for fut in as_completed(futs):
            sid, rank, admitted, stats = fut.result()
            portfolios[sid][rank] = (admitted, stats)
            done_cnt += 1
            if done_cnt % 10 == 0 or done_cnt == len(slot_jobs):
                print(
                    f"[{arm}] writers {done_cnt}/{len(slot_jobs)} wall={round(time.monotonic()-t_arm_start, 1)}s",
                    flush=True,
                )

    # Freeze per-case portfolios
    for sid in cohort:
        probes = []
        for rank in sorted(portfolios[sid]):
            probes.extend(portfolios[sid][rank][0])
        write_json(
            gen_dir / "cases" / sid / "frozen.json",
            {"case": sid, "arm": arm, "probes": probes},
        )
        write_json(
            gen_dir / "cases" / sid / "agentic_construct" / "selection.json",
            selections[sid],
        )

    t_freeze = round(time.monotonic() - t_arm_start, 2)
    print(f"[{arm}] frozen all {len(cohort)} cases in {t_freeze}s; starting D/R replay...", flush=True)

    # Step 4: Isolated Delivered (D) + Reference (R) Docker Replay
    replay_jobs = []
    for sid in cohort:
        root = gen_dir / "cases" / sid
        probes = read_json(root / "frozen.json")["probes"]
        out_case = eval_dir / "cases" / sid
        out_case.mkdir(parents=True, exist_ok=True)
        for rank, probe in enumerate(probes, 1):
            replay_jobs.append((sid, root, out_case, rank, probe))

    replay_rows = []
    with ThreadPoolExecutor(max_workers=12) as pool:
        futs = [
            pool.submit(replay_one, root, out_case, eval_slots[sid], rank, probe)
            for sid, root, out_case, rank, probe in replay_jobs
        ]
        for fut in as_completed(futs):
            replay_rows.append(fut.result())

    t_total = round(time.monotonic() - t_arm_start, 2)
    replay_rows.sort(key=lambda r: (cohort.index(r["case"]), r["construct_rank"]))
    write_json(eval_dir / "replay_summary.json", replay_rows)

    # Step 5: Exact Token & Per-Case Metrics
    case_stats = []
    for sid in cohort:
        plan_usage = _sum_usage([plan_dir / "cases" / sid / "design" / "response.json"])
        writer_resps = sorted(
            (gen_dir / "cases" / sid / "agentic_construct" / "exec").glob(
                "slot_*/agent/*_response.json"
            )
        )
        writer_usage = _sum_usage(writer_resps)
        sub_rows = [r for r in replay_rows if r["case"] == sid]
        admitted_n = len(sub_rows)
        dr_diff = [r for r in sub_rows if r["obs_diff_deliv_vs_ref"] is True]
        repro_diff = [
            r for r in dr_diff if r["reproduced_delivered"] is True
        ]
        case_stats.append(
            {
                "case": sid,
                "arm": arm,
                "extract_sec": reverse_packets[sid]["extract_sec"] if arm == "reverse_facts" else 0.0,
                "plan_sec": plan_times[sid],
                "admitted": admitted_n,
                "dr_diff_probes": len(dr_diff),
                "stable_dr_diff_probes": len(repro_diff),
                "plan_prompt": plan_usage["prompt"],
                "plan_reasoning": plan_usage["reasoning"],
                "plan_total": plan_usage["total"],
                "writer_calls": writer_usage["calls"],
                "writer_prompt": writer_usage["prompt"],
                "writer_reasoning": writer_usage["reasoning"],
                "writer_total": writer_usage["total"],
                "total_tokens": plan_usage["total"] + writer_usage["total"],
                "total_reasoning": plan_usage["reasoning"] + writer_usage["reasoning"],
            }
        )

    # Write human-auditable D-vs-R diff pack for strict same-cause adjudication
    pack_lines = [f"# {arm} — D-vs-R Diff Adjudication Pack\n"]
    for sid in cohort:
        sub_rows = [r for r in replay_rows if r["case"] == sid and r["obs_diff_deliv_vs_ref"]]
        sel_by_rank = {s["rank"]: s for s in selections[sid]}
        pack_lines.append(f"## {sid} ({len(sub_rows)} D!=R probes)\n")
        for r in sub_rows:
            obs_file = eval_dir / "cases" / sid / f"{r['construct_rank']:02d}" / "observation.json"
            obs = read_json(obs_file)
            d_ev = strip_epoch_ms(obs["delivered_graft_ev"])
            r_ev = strip_epoch_ms(obs["reference_graft_ev"])
            diffs = list(differences(d_ev, r_ev))[:12]
            slot_rank = int(r["exec_dir"].split("/")[0].replace("slot_", ""))
            plan_item = sel_by_rank.get(slot_rank, {})
            pack_lines.append(
                f"### {sid} probe #{r['construct_rank']:02d} (slot {slot_rank:02d}, repro={r['reproduced_delivered']})\n"
                f"- Plan keep: {plan_item.get('contrast', '')}\n"
                f"- Plan change: {plan_item.get('change', '')}\n"
                f"- Plan read: {plan_item.get('read', '')}\n"
                f"- D vs R diffs:\n" + "\n".join(f"  - {d}" for d in diffs) + "\n"
            )
    (arm_dir / "adjudication_pack.md").write_text("\n".join(pack_lines))

    summary = {
        "arm": arm,
        "cases": len(cohort),
        "freeze_wall_sec": t_freeze,
        "total_wall_sec": t_total,
        "admitted_total": sum(c["admitted"] for c in case_stats),
        "cases_with_dr_diff": sum(1 for c in case_stats if c["dr_diff_probes"] > 0),
        "cases_with_stable_dr_diff": sum(1 for c in case_stats if c["stable_dr_diff_probes"] > 0),
        "plan_tokens": sum(c["plan_total"] for c in case_stats),
        "plan_reasoning": sum(c["plan_reasoning"] for c in case_stats),
        "writer_tokens": sum(c["writer_total"] for c in case_stats),
        "writer_reasoning": sum(c["writer_reasoning"] for c in case_stats),
        "total_tokens": sum(c["total_tokens"] for c in case_stats),
        "total_reasoning": sum(c["total_reasoning"] for c in case_stats),
        "per_case": case_stats,
    }
    write_json(arm_dir / "summary.json", summary)
    return summary


def main():
    out_root = Path(sys.argv[1])
    cohort_name = sys.argv[2] if len(sys.argv) > 2 else "dev8"
    cohort = DEV16 if cohort_name == "dev16" else DEV8
    out_root.mkdir(parents=True, exist_ok=True)
    print(f"Loading blind inputs and evaluation contexts for {cohort_name} ({len(cohort)} cases)...", flush=True)
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(cohort, repo_reader=reader)
        history, _ = load_evaluation_context()
        eval_slots = {
            sid: {side: slot_for(sid, side, history) for side in ("delivered", "reference")}
            for sid in cohort
        }
        paths = {
            sid: reader.paths_at(
                image_id=bases[sid]["__base_slot__"]["checkpoint"]["image_id"],
                head=bases[sid]["__base_slot__"]["checkpoint"]["head"],
            )
            for sid in cohort
        }

        print("Preparing base grounded evidence + pure-program Reverse Behavioral Facts v2...", flush=True)
        base_evidences = {}
        reverse_packets = {}
        for sid in cohort:
            ev = grounded_inputs(sid, pairs[sid], "grounded_minimal", CHECKS_DIR)
            base_evidences[sid] = ev
            t0 = time.monotonic()
            args, _, obs = catalog_inputs(sid, False)
            pkt = build_reverse_facts_packet(
                tasks[sid]["submitted_patch"],
                args,
                obs,
                pairs=ev["pairs"],
                issue_text=tasks[sid]["issue"],
            )
            pkt["extract_sec"] = round(time.monotonic() - t0, 3)
            reverse_packets[sid] = pkt
            print(
                f"  {sid}: extract={pkt['extract_sec']:.2f}s unex={pkt['n_unexercised']} cooc={pkt['n_cooccur']} chains={pkt['n_chains']} splits={pkt['n_splits']} chars={len(pkt['text'])}",
                flush=True,
            )

        res_a = run_arm(
            "control", cohort, out_root, tasks, pairs, delivered, bases, paths,
            eval_slots, base_evidences, reverse_packets, reader,
        )
        res_b = run_arm(
            "reverse_facts", cohort, out_root, tasks, pairs, delivered, bases, paths,
            eval_slots, base_evidences, reverse_packets, reader,
        )

    combined = {"control": res_a, "reverse_facts": res_b}
    write_json(out_root / "summary.json", combined)
    with (out_root / "comparison.tsv").open("w", newline="") as f:
        rows = res_a["per_case"] + res_b["per_case"]
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()), delimiter="\t")
        w.writeheader()
        w.writerows(rows)

    print(f"\n=== {cohort_name.upper()} END-TO-END ABLATION SUMMARY ===")
    for arm in ("control", "reverse_facts"):
        s = combined[arm]
        print(
            f"{arm:14s}: admitted={s['admitted_total']}/{len(cohort)*10}  D!=R cases={s['cases_with_dr_diff']}/{len(cohort)} "
            f"(stable={s['cases_with_stable_dr_diff']}/{len(cohort)})  plan_tok={s['plan_tokens']:,} "
            f"(reas={s['plan_reasoning']:,})  total_tok={s['total_tokens']:,} "
            f"(reas={s['total_reasoning']:,})  freeze={s['freeze_wall_sec']}s"
        )


if __name__ == "__main__":
    main()
