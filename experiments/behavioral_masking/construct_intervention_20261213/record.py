"""Select reviewed observations by the displayed ID prefix from the frozen template."""

import argparse
import csv
import sys
from pathlib import Path

from experiments.behavioral_masking.construct_budget_20261212.reviews import (
    LABELS,
    write,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with (args.run / "reviews.tsv").open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    selected = []
    for line in sys.stdin:
        case, prefix, *judgment = line.strip().split("|")
        if len(prefix) < 12:
            raise ValueError("Use the 12-digit ID shown in case_view")
        (row,) = [
            r for r in rows if r["case"] == case and r["evidence_id"].startswith(prefix)
        ]
        if judgment[0] in {"unknown", "miss"}:
            judgment.extend(["", ""])
        row.update(zip(LABELS, judgment, strict=True))
        selected.append(row)
    write(args.out, selected)


if __name__ == "__main__":
    main()
