"""Summarize observed host syntax by actual file suffix, without inferring a repository language."""

import sys
from collections import Counter, defaultdict
from pathlib import Path

from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)


def main(cohort, out):
    out.mkdir()
    cases = {row["key"]: row for row in read_rows(cohort / "cases.tsv")}
    totals = defaultdict(Counter)
    counts = defaultdict(Counter)
    for row in read_rows(cohort / "syntax.tsv"):
        k, suffix = row["key"], row["suffix"]
        n = int(row["calls"])
        counts[k][suffix] += n
        bucket = totals["dev" if cases[k]["group"] == "dev" else "external", suffix]
        bucket.update(
            calls=n, possible=n * int(row["possible"]), direct=n * int(row["direct"])
        )
    output = []
    for (split, suffix), stats in sorted(totals.items()):
        keys = [
            k
            for k in counts
            if counts[k][suffix] and (cases[k]["group"] == "dev") == (split == "dev")
        ]
        output.append(
            {
                "split": split,
                "suffix": suffix,
                "deliveries": len(keys),
                "any_candidate": sum(bool(int(cases[k]["choices"])) for k in keys),
                **stats,
            }
        )
    save(out / "suffix.tsv", output)
    breakdown = []
    for k in sorted(counts):
        row = cases[k]
        breakdown.append(
            {
                "key": k,
                "task": row["task"],
                "group": row["group"],
                "language": row["language"],
                "host_call_counts": str(dict(counts[k])),
            }
        )
    save(out / "by_case.tsv", breakdown)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
