"""Replay frozen Construct probes on isolated D and R snapshots before manual attribution."""

import argparse
import csv
import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.probe import select_probe_event
from research.v6_host_graft_20261206.adjudicate import evidence_rows
from research.v6_host_graft_20261206.case_inputs import (
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.evaluation import strip_epoch_ms
from research.v6_host_graft_20261206.exp_runtime import run_in_slot
from research.v6_host_graft_20261206.p0_regression import has_missing_build_error


def _preview(obj):
    value = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return value if len(value) <= 180 else value[:180] + "…"


def differences(d, r, path="$"):
    """Show distinct JSON leaves, distinguishing absent fields, nulls and booleans."""
    if isinstance(d, dict) and isinstance(r, dict):
        for k in sorted(d.keys() | r.keys()):
            key = f"{path}[{json.dumps(k, ensure_ascii=False)}]"
            if k in d and k in r:
                yield from differences(d[k], r[k], key)
            elif k in d:
                yield f"{key} {_preview(d[k])} → <absent>"
            else:
                yield f"{key} <absent> → {_preview(r[k])}"
    elif isinstance(d, list) and isinstance(r, list):
        if len(d) != len(r):
            yield f"{path}.length {len(d)} → {len(r)}"
        for i, (left, right) in enumerate(zip(d, r, strict=False)):
            yield from differences(left, right, f"{path}[{i}]")
    elif not typed_equal(d, r):
        yield f"{path} {_preview(d)} → {_preview(r)}"


def _observe(native):
    event, status, _ = select_probe_event(native)
    if has_missing_build_error(native["output_tail"]):
        status = "missing_build"
    return event, status


def replay_one(root, out, slots, rank, probe):
    sid = root.name
    cid = probe["candidate_id"]
    file = root / "agentic_construct" / "exec" / probe["exec_dir"] / "probe_run.txt"
    raw = file.read_bytes()
    code = raw.decode()
    if probe["case"] != sid or code != probe["graft_arm_code"]:
        raise ValueError(f"{sid}/{cid}: probe differs from frozen candidate")
    if probe["delivered_slot"]["checkpoint"] != slots["delivered"]["checkpoint"]:
        raise ValueError(
            f"{sid}/{cid}: submitted snapshot differs from frozen candidate"
        )
    directory = out / f"{rank:02d}"
    row = {
        "case": sid,
        "construct_rank": rank,
        "candidate_id": f"{cid}#{rank:02d}",
        "source_candidate_id": cid,
        "exec_dir": probe["exec_dir"],
        "probe_sha256": hashlib.sha256(raw).hexdigest(),
        "is_stage3": True,
        "contract_grades": [],
        "confirmed_contracts": [],
    }
    for side, prefix in (("delivered", "delivered"), ("reference", "ref")):
        native = run_in_slot(slots[side], side, code, directory, pool=None)
        event, status = _observe(native)
        row[side + "_graft_ev"] = event
        row[prefix + "_status"] = status
        row[prefix + "_valid"] = status == "ok"
    d = strip_epoch_ms(row["delivered_graft_ev"])
    r = strip_epoch_ms(row["reference_graft_ev"])
    row["reproduced_delivered"] = (
        typed_equal(d, strip_epoch_ms(probe["delivered_graft_ev"]))
        if row["delivered_valid"]
        else None
    )
    row["obs_diff_deliv_vs_ref"] = (
        not typed_equal(d, r) if row["delivered_valid"] and row["ref_valid"] else None
    )
    row["evidence_id"] = evidence_rows([row], [])[0]["evidence_id"]
    write_json(directory / "observation.json", row)
    return row


def save_case(directory, rows):
    rows.sort(key=lambda row: row["construct_rank"])
    with (directory / "diff.tsv").open("w") as f:
        writer = csv.writer(f, delimiter="\t", lineterminator="\n")
        writer.writerow(
            ["candidate_id", "D", "R", "D_reproduced", "D_to_R", "evidence_id"]
        )
        for row in rows:
            diff = row["obs_diff_deliv_vs_ref"]
            if diff is None:
                display = "ungraded"
            elif diff:
                changes = list(
                    differences(
                        strip_epoch_ms(row["delivered_graft_ev"]),
                        strip_epoch_ms(row["reference_graft_ev"]),
                    )
                )
                display = " | ".join(changes[:8])
                if len(changes) > 8:
                    display += f" | … (+{len(changes) - 8})"
            else:
                display = "equal"
            writer.writerow(
                [
                    row["candidate_id"],
                    row["delivered_status"],
                    row["ref_status"],
                    row["reproduced_delivered"],
                    display,
                    row["evidence_id"],
                ]
            )
    write_json(directory / "observations.json", rows)
    print(
        directory.name,
        len(rows),
        "probes",
        Counter(r["obs_diff_deliv_vs_ref"] for r in rows),
        flush=True,
    )


def evaluate(run, out, cases, workers, rebuild=None):
    roots = {sid: run / "cases" / sid for sid in cases}
    frozen = {sid: read_json(root / "frozen.json") for sid, root in roots.items()}
    for sid, portfolio in frozen.items():
        if portfolio["case"] != sid:
            raise ValueError(f"{sid}: wrong case in frozen portfolio")
    history, _ = load_evaluation_context()
    out.mkdir(parents=True)
    write_json(
        out / "plan.json",
        {
            "run": str(run.resolve()),
            "cases": cases,
            "workers": workers,
            "rebuild": rebuild,
        },
    )
    by_case = {sid: [] for sid in cases}
    with ThreadPoolExecutor(max_workers=workers) as executor:
        jobs = []
        for sid, portfolio in frozen.items():
            directory = out / "cases" / sid
            directory.mkdir(parents=True)
            if not portfolio["probes"]:
                save_case(directory, [])
                continue
            slots = {
                side: slot_for(sid, side, history)
                for side in ("delivered", "reference")
            }
            if rebuild and sid == rebuild[0]:
                for slot in slots.values():
                    slot["build_commands"] = [rebuild[1]]
            for rank, probe in enumerate(portfolio["probes"], 1):
                jobs.append(
                    executor.submit(
                        replay_one, roots[sid], directory, slots, rank, probe
                    )
                )
        for job in as_completed(jobs):
            row = job.result()
            sid = row["case"]
            by_case[sid].append(row)
            if len(by_case[sid]) == len(frozen[sid]["probes"]):
                save_case(out / "cases" / sid, by_case[sid])
    rows = [row for portfolio in by_case.values() for row in portfolio]
    write_json(out / "graded_rows.json", rows)
    write_json(
        out / "summary.json",
        {
            "cases": cases,
            "empty_cases": [sid for sid in cases if not by_case[sid]],
            "probes": len(rows),
            "delivered_status": Counter(row["delivered_status"] for row in rows),
            "ref_status": Counter(row["ref_status"] for row in rows),
            "changed_on_replay": [
                row["candidate_id"]
                for row in rows
                if row["reproduced_delivered"] is False
            ],
            "valid_pairs": sum(
                row["obs_diff_deliv_vs_ref"] is not None for row in rows
            ),
            "raw_differences": sum(
                row["obs_diff_deliv_vs_ref"] is True for row in rows
            ),
            "raw_difference_cases": sorted(
                {row["case"] for row in rows if row["obs_diff_deliv_vs_ref"]}
            ),
        },
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--cases", default="ALL37", help="Comma-separated case IDs or ALL37"
    )
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--rebuild", nargs=2, metavar=("CASE", "BUILD"))
    args = parser.parse_args()
    cases = (
        sorted(SUITE_PY10 + SUITE_HOLDOUT13 + SUITE_DEV14)
        if args.cases == "ALL37"
        else [sid.strip() for sid in args.cases.split(",")]
    )
    if not all(cases) or len(set(cases)) != len(cases):
        parser.error("Specify distinct case IDs")
    if args.rebuild and args.rebuild[0] not in cases:
        parser.error("rebuild case is not scheduled")
    evaluate(args.run, args.out, cases, args.workers, args.rebuild)


if __name__ == "__main__":
    main()
