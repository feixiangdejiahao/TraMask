"""Compare a case across frozen runs for human attribution. All indices start at one."""

import argparse
import csv
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_budget_20261212.score import audit_slots
from experiments.behavioral_masking.construct_intervention_20261213.case_view import (
    json_text,
)
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    differences,
)
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM, ROOT

FAILURES = RESULTS_BM / "20261109_combination_alternatives_n88_r01/cases"


def matching_rows(path, sid):
    with path.open(newline="") as f:
        return [r for r in csv.DictReader(f, delimiter="\t") if r["case"] == sid]


def clip(text, limit):
    if not limit or len(text) <= limit:
        return text
    return text[: limit * 2 // 3] + " … " + text[-max(1, limit // 3) :]


def benchmark(sid, indices):
    path = FAILURES / sid / "evaluation_failures.json"
    report = read_json(path)
    failures = report["failed_tests"]
    print(sid, path, report["status_counts"])
    if indices is None:
        for i, failure in enumerate(failures[:6], 1):
            text = " ".join(failure["message"].split())
            print(i, failure["name"], clip(text, 185))
        if len(failures) > 6:
            print(f"… {len(failures) - 6} more. Use --failures to show all.")
    else:
        for i in indices or range(1, len(failures) + 1):
            failure = failures[i - 1]
            print(i, failure["name"], failure["message"])
    criteria = ROOT / "research/construct_projection_20261212/bench_criteria.tsv"
    for row in matching_rows(criteria, sid):
        print("Criterion", row["mechanism"], row["evidence"].split(" 依据见")[0])
    causes = ROOT / "research/false_alarm_audit_20261212/causes.tsv"
    for row in matching_rows(causes, sid):
        print("Historical note", row["reason"])


def show(run, args):
    case = run / "gen/cases" / args.case
    probes = read_json(case / "frozen.json")["probes"]
    reviews = matching_rows(run / "reviews.tsv", args.case)
    print("\n", run, args.case, "portfolio", reviews[0]["evidence_id"][:12])
    for row in audit_slots(case, allow_fewer=True):
        slot = row["slot_rank"]
        if args.slots and slot not in args.slots:
            continue
        rank = row["construct_rank"]
        if not rank:
            print(f"slot {slot}", row["status"], row["align_status"], row["record"])
            continue
        probe = probes[rank - 1]
        path = run / "eval/cases" / args.case / f"{rank:02d}/observation.json"
        result = read_json(path)
        eid = result["evidence_id"]
        if reviews[rank]["evidence_id"] != eid:
            raise ValueError(f"Review template does not match replay at {path}")
        print(
            f"slot {slot} rank {rank}",
            eid[:12],
            probe["test_id"],
            "D/R",
            result["delivered_status"],
            result["ref_status"],
            "D0=D",
            result["reproduced_delivered"],
        )
        if args.code:
            print(probe["stage3_imports"], probe["stage3_body"], sep="\n")
        d0 = probe["delivered_graft_ev"]
        d = result["delivered_graft_ev"]
        r = result["reference_graft_ev"]
        if args.slots or args.code:
            for name, value in (("D0", d0), ("D", d), ("R", r)):
                print(name, clip(json_text(value), args.limit))
        else:
            limit = args.limit if args.limit is not None else 280
            print("D", clip(json_text(d), limit))
            for name, value in (("D→D0", d0), ("D→R", r)):
                delta = " | ".join(differences(d, value))
                print(name, clip(delta, limit) if delta else "equal")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case")
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--slots", type=int, nargs="+", help="original generator slots")
    parser.add_argument("--code", action="store_true")
    parser.add_argument(
        "--limit", type=int, help="characters per line, 0 for unlimited"
    )
    parser.add_argument(
        "--failures", nargs="*", type=int, help="original failed test IDs"
    )
    args = parser.parse_args()
    if args.failures and min(args.failures) < 1:
        parser.error("failure indices start at one")
    benchmark(args.case, args.failures)
    for run in args.runs:
        show(run, args)


if __name__ == "__main__":
    main()
