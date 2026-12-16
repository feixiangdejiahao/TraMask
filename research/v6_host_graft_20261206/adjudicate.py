"""Join human root-cause findings to exact frozen observations outside the blind pipeline."""
from __future__ import annotations

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from research.v6_host_graft_20261206.case_inputs import frozen_identity


def evidence_rows(graded, references):
    """Offer every observation and failed predicate for assessment, including withheld alarms."""
    reviews = {(r["case"], r["candidate_id"]): r for r in references}
    result = []
    for row in graded:
        if not row["is_stage3"]:
            continue  # Native P0 bypasses all three model stages.
        key = row["case"], row["candidate_id"]
        for side, target in (("D", "delivered"), ("R", "reference")):
            review = row if side == "D" else reviews.get(key)
            confirmed = {c["contract_index"]: c for c in review["confirmed_contracts"]} if review else {}
            for item in [None, *row["contract_grades"]]:
                if item is None:
                    if side == "R":
                        continue
                    index, stage = "observation", "construct"
                else:
                    if item[target]["status"] != "fail":
                        continue
                    index = item["contract_index"]
                    stage = "review" if index in confirmed else "oracle"
                identity = frozen_identity([row["probe_sha256"], key, side, index,
                                            item["contract"] if item else None,
                                            row["delivered_graft_ev"], row["reference_graft_ev"]])
                result.append({
                    "case": key[0], "candidate_id": key[1], "side": side, "index": str(index),
                    "evidence_id": identity, "stage": stage,
                    "primary": confirmed[index]["primary"] if index in confirmed else False,
                    "pair": item["criterion"] if item else "",
                    "path": str(item["contract"]["path"]) if item else "",
                    "judgment": "", "defect_id": "", "both_fail_cause": "", "evidence": "",
                })
    return result


def apply_judgments(rows, annotations):
    by_id = {r["evidence_id"]: r for r in rows}
    if len(by_id) != len(rows):
        raise ValueError("Duplicate evidence")
    for a in annotations:
        if a["evidence_id"] not in by_id:
            raise ValueError(f"Unknown or duplicate evidence for {a['candidate_id']} {a['side']} {a['index']}")
        row = by_id.pop(a["evidence_id"])
        if any(a[k] != row[k] for k in ("case", "candidate_id", "side", "index")):
            raise ValueError(f"Mismatched evidence for {a['candidate_id']}")
        label = a["judgment"]
        if not label:
            continue
        allowed = {"ambiguous", "invalid_execution", "false_alarm"}
        allowed.update({"benchmark_defect", "additional_defect"} if row["side"] == "D" else {"reference_deviation"})
        if label not in allowed or not a["evidence"].strip():
            raise ValueError(f"Unsupported or unsubstantiated judgment: {a}")
        if label in ("benchmark_defect", "additional_defect") and not a["defect_id"].strip():
            raise ValueError(f"Missing defect_id: {a}")
        relation = a["both_fail_cause"]
        if relation not in ({"same", "different", "unknown"} if row["pair"] == "both_fail" else {""}):
            raise ValueError(f"Inconsistent shared-failure attribution: {a}")
        for k in ("judgment", "defect_id", "both_fail_cause", "evidence"):
            row[k] = a[k]


def summarize(rows):
    """An adjudicated failure is also evidence at each preceding stage."""
    stages = ["construct", "oracle", "review"]
    findings = defaultdict(set)
    for r in rows:
        if r["judgment"] not in ("benchmark_defect", "additional_defect"):
            continue
        for stage in stages[:stages.index(r["stage"]) + 1]:
            findings[r["judgment"], stage].add((r["case"], r["defect_id"]))
        if r["primary"]:
            findings[r["judgment"], "primary"].add((r["case"], r["defect_id"]))
    summary = {}
    for kind in ("benchmark_defect", "additional_defect"):
        summary[kind] = {}
        for stage in [*stages, "primary"]:
            roots = findings[kind, stage]
            summary[kind][stage] = {"cases": sorted({sid for sid, _ in roots}), "defects": len(roots)}
    # Count each submission and cause once even when several probes expose it.
    supported = defaultdict(list)
    risky = set()
    for r in rows:
        if r["side"] != "D" or r["stage"] != "review":
            continue
        if r["judgment"] in ("benchmark_defect", "additional_defect"):
            supported[r["case"], r["defect_id"]].append(r["evidence_id"])
        else:
            risky.add(r["case"])
    supported_cases = {sid for sid, _ in supported}
    summary["D_confirmed_cases"] = {
        "has_supported_finding": sorted(supported_cases),
        "also_has_unsupported_item": sorted(risky & supported_cases),
        "no_supported_finding": sorted(risky - supported_cases),
    }
    summary["D_confirmed_defects"] = [
        {"case": sid, "defect_id": defect, "evidence_ids": ids}
        for (sid, defect), ids in sorted(supported.items())
    ]
    for side in ("D", "R"):
        alarms = [r for r in rows if r["side"] == side and r["stage"] != "construct"]
        for group, selected in (
            ("alarms", alarms),
            ("confirmed", [r for r in alarms if r["stage"] == "review"]),
            ("primary", [r for r in alarms if r["primary"]]),
        ):
            summary[f"{side}_{group}"] = dict(Counter(r["judgment"] or "unassessed" for r in selected))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--judgments", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    ref = args.run / "reference_review_rows.json"
    rows = evidence_rows(read_json(args.run / "graded_rows.json"), read_json(ref) if ref.exists() else [])
    if args.judgments:
        with args.judgments.open() as f:
            apply_judgments(rows, csv.DictReader(f, delimiter="\t"))
    args.out.mkdir(parents=True)
    with (args.out / "evidence.tsv").open("w") as f:
        fields = ["case", "candidate_id", "side", "index", "evidence_id", "stage", "primary",
                  "pair", "path", "judgment", "defect_id", "both_fail_cause", "evidence"]
        writer = csv.DictWriter(f, fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    write_json(args.out / "summary.json", summarize(rows))


if __name__ == "__main__":
    main()
