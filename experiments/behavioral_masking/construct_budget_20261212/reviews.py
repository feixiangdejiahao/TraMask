"""Offer one fixed row per replay, plus a whole-portfolio row for miss or unknown."""

import argparse
import csv
import os
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_projection_20261212 import (
    score as projection,
)
from research.v6_host_graft_20261206.case_inputs import ROOT, frozen_identity

LABELS = ("judgment", "mechanism", "evidence", "comparison", "reference_note")
FIELDS = (
    "case",
    "rank",
    "evidence_id",
    "slot_rank",
    "candidate_id",
    "receipt",
    *LABELS,
)


def portfolio_id(run, sid, events):
    # Distinguish even two empty portfolios for the same submission in separate arms.
    return frozen_identity(
        [os.path.relpath(run.resolve(), ROOT), sid, [r["evidence_id"] for r in events]]
    )


def choices(run, evaluation):
    for sid, events in projection.collect(run, [evaluation]).items():
        source = run / "cases" / sid / "frozen.json"
        yield {
            "case": sid,
            "rank": 0,
            "evidence_id": portfolio_id(run, sid, events),
            "receipt": str(source),
        }
        for probe, row in zip(read_json(source)["probes"], events, strict=True):
            yield {
                "case": sid,
                "rank": row["construct_rank"],
                "evidence_id": row["evidence_id"],
                "slot_rank": probe["slot_rank"],
                "candidate_id": row["candidate_id"],
                "receipt": row["receipt"],
            }


def write(path, rows):
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=FIELDS, delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def selected(paths):
    """Read the edited templates, including partitions reviewed independently."""
    judgments = {}
    for path in paths:
        with path.open(newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            if reader.fieldnames != list(FIELDS):
                raise ValueError(
                    f"{path}: expected the frozen review template with evidence_id"
                )
            for row in reader:
                if not any(row[k] for k in LABELS):
                    continue
                sid = row["case"]
                if sid in judgments:
                    raise ValueError(f"duplicate judgment {sid}")
                if not row["mechanism"].strip() or not row["evidence"].strip():
                    raise ValueError(f"missing mechanism or evidence for {sid}")
                judgments[sid] = row
    return judgments


def link(paths, run, graded, rank_to_slot):
    judgments = selected(paths)
    if judgments.keys() != graded.keys():
        raise ValueError(
            f"missing or unexpected judgments: {sorted(judgments.keys() ^ graded.keys())}"
        )
    evidence = []
    for sid in sorted(graded):
        row = judgments[sid]
        rank = int(row["rank"])
        label = row["judgment"]
        if not 0 <= rank <= len(graded[sid]):
            raise ValueError(f"{sid}: unknown frozen rank {rank}")
        if rank == 0:
            if row["evidence_id"] != portfolio_id(run, sid, graded[sid]):
                raise ValueError(f"{sid}: wrong frozen portfolio evidence_id")
            if label not in {"miss", "unknown"} or any(
                row[k]
                for k in ("slot_rank", "candidate_id", "comparison", "reference_note")
            ):
                raise ValueError(
                    f"{sid}: rank zero requires a whole-portfolio miss or unknown"
                )
            row.update(
                status=label,
                ref_status="",
                reproduced="",
                receipt=str(run / "cases" / sid / "frozen.json"),
            )
        else:
            event = graded[sid][rank - 1]
            if (
                row["evidence_id"] != event["evidence_id"]
                or row["candidate_id"] != event["candidate_id"]
                or row["slot_rank"] != str(rank_to_slot[sid, rank])
            ):
                raise ValueError(
                    f"{sid}: evidence_id or probe does not match replay at rank {rank}"
                )
            if event["delivered_status"] != "ok":
                raise ValueError(f"{sid}: invalid D event at rank {rank}")
            if label not in {"direct", "text_only"}:
                raise ValueError(f"{sid}: select a direct or text_only observation")
            if (
                row["comparison"] not in {"contrast", "blocked"}
                or not row["reference_note"].strip()
            ):
                raise ValueError(f"{sid}: incomplete reference review")
            if row["comparison"] == "contrast" and (
                label != "direct" or event["obs_diff_deliv_vs_ref"] is not True
            ):
                raise ValueError(
                    f"{sid}: contrast requires a direct hit and paired difference"
                )
            row.update(
                status="hit",
                ref_status=event["ref_status"],
                reproduced=event["reproduced_delivered"],
                receipt=event["receipt"],
            )
        evidence.append(row)
    return evidence


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    write(args.out, list(choices(args.run, args.evaluation)))
