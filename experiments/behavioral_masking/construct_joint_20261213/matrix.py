"""Count exact table labels and reported outcomes, without assigning a causal score."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import reported_row_phases
from experiments.behavioral_masking.construct_intervention_20261213.sources import table

LABELS = ["00", "01", "10", "11"]


def measure(event):
    phases = reported_row_phases(event)
    labels = (
        [
            row.get("input") if isinstance(row, dict) else None
            for row in event["value"]["rows"]
        ]
        if phases
        else []
    )
    # Count alternative output shapes as format violations, never as valid rows.
    value = event["value"] if event and event["outcome"] == "returned" else None
    keyed = isinstance(value, dict) and set(value) == set(LABELS)
    nested = isinstance(value, dict) and isinstance(value.get("rows"), dict)
    matched = labels == LABELS
    return {
        "keyed_object": keyed,
        "nested_object": nested,
        "order": matched,
        "terminal": matched
        and all(p in {"operation", "read", "observed"} for p in phases),
        "observed": matched and all(p == "observed" for p in phases),
        "labels": labels,
        "phases": phases,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = []
    counts = Counter()
    for sid in read_json(args.run / "plan/plan.json")["cases"]:
        case = args.run / "gen/cases" / sid
        plan = read_json(args.run / "plan/cases" / sid / "selection.json")
        for q in plan:
            if "invalid" in q:
                counts["invalid"] += 1
                continue
            if [
                line[:2]
                for line in q["change"].splitlines()
                if line[:4] in {"00: ", "01: ", "10: ", "11: "}
            ] != LABELS:
                raise ValueError(f"{sid} {q['rank']}: expected four planned rows")
            counts["sent"] += 1
        for probe in read_json(case / "frozen.json")["probes"]:
            row = {
                "case": sid,
                "slot": probe["slot_rank"],
                "rank": probe["construct_rank"],
            }
            replay = read_json(
                args.run
                / "eval/cases"
                / sid
                / f"{row['rank']:02d}"
                / "observation.json"
            )
            counts["admitted"] += 1
            for phase, event in (
                ("D0", probe["delivered_graft_ev"]),
                ("D", replay["delivered_graft_ev"]),
                ("R", replay["reference_graft_ev"]),
            ):
                for key, value in measure(event).items():
                    row[f"{phase}_{key}"] = value
                    if value is True:
                        counts[f"{phase}_{key}"] += 1
            for key in ("order", "terminal", "observed"):
                if all(row[f"{phase}_{key}"] for phase in ("D0", "D", "R")):
                    counts["all_" + key] += 1
            rows.append(row)
    args.out.mkdir(parents=True)
    table(args.out / "rows.tsv", rows)
    write_json(args.out / "summary.json", counts)
    print(counts)


if __name__ == "__main__":
    main()
