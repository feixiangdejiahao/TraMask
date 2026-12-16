"""Inspect frozen scripts and their per-row phase reports without changing scores."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import reported_row_phases, wrap_stage3_atomic_test


def inspect(run):
    replays = {
        (row["case"], row["construct_rank"]): row
        for row in read_json(run / "eval/graded_rows.json")
    }
    for case in read_json(run / "gen/plan.json")["cases"]:
        frozen = read_json(run / "gen/cases" / case / "frozen.json")
        for probe in frozen["probes"]:
            rank = probe["construct_rank"]
            replay = replays.pop((case, rank))
            if probe["candidate_id"] != replay["source_candidate_id"]:
                raise ValueError(f"{case}/{rank}: replay belongs to another program")
            wrapped = wrap_stage3_atomic_test(
                {"body": probe["stage3_body"], "imports": probe["stage3_imports"]},
                slot_dest=probe["host_path"],
                slot_cmd=probe["delivered_slot"]["command"],
            )
            if wrapped["ok"]:
                status = (
                    "identical"
                    if wrapped["code"] == probe["graft_arm_code"]
                    else "changed"
                )
            else:
                status = wrapped["reason"]
            record = {
                "run": str(run),
                "case": case,
                "slot": probe["slot_rank"],
                "rank": rank,
                "evidence_id": replay["evidence_id"],
                "rewrap": status,
            }
            for side, event in (
                ("D0", probe["delivered_graft_ev"]),
                ("D", replay["delivered_graft_ev"]),
                ("R", replay["reference_graft_ev"]),
            ):
                phases = reported_row_phases(event)
                record[side] = ",".join(phases)
                if event is None:
                    kind = "no_event"
                elif event["outcome"] == "threw":
                    kind = "threw"
                elif event["value"] is None:
                    kind = "null_return"
                elif not phases:
                    kind = "no_rows"
                elif "observed" in phases:
                    kind = "reported_observation"
                elif "unreported" in phases:
                    kind = "incomplete_report"
                elif set(phases) == {"setup"}:
                    kind = "reported_setup_only"
                else:
                    kind = "reported_operation_or_read_error"
                record[side + "_kind"] = kind
            yield record
    if replays:
        raise ValueError(f"{run}: unmatched replays")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    summary = {}
    records = []
    for run in args.runs:
        rows = list(inspect(run))
        summary[str(run)] = {
            "admitted": len(rows),
            "rewrap": Counter(r["rewrap"] for r in rows),
            **{
                side: {
                    "probes": Counter(r[side + "_kind"] for r in rows),
                    "rows": Counter(
                        p for r in rows if r[side] for p in r[side].split(",")
                    ),
                }
                for side in ("D0", "D", "R")
            },
        }
        records.extend(rows)
    args.out.mkdir(parents=True)
    write_json(args.out / "summary.json", summary)
    if records:
        with (args.out / "probes.tsv").open("w") as stream:
            writer = csv.DictWriter(stream, fieldnames=records[0], delimiter="\t")
            writer.writeheader()
            writer.writerows(records)


if __name__ == "__main__":
    main()
