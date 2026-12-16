"""Count where candidates survive on a newly generated panel, without replaying a ranker."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def summarize(panel, out):
    cases = []
    families = []
    totals = {}
    for key, stats in read_json(panel / "summary.json").items():
        directory = panel / key
        raw = read_json(directory / "origins.json")
        pool = Counter(
            row["generator"] for row in read_json(directory / "program.json")
        )
        choices = read_json(directory / "choices.json")
        valid = [row for row in choices if "invalid" not in row]
        program = Counter(
            row["generator"] for row in valid if row["path"]["origin"] == "program"
        )
        assert sum(raw.values()) == stats["candidates"]
        assert pool.total() == stats["unique"]
        assert program <= pool <= Counter(raw)
        assert len(choices) == stats["n"] <= 10
        split = "external" if stats["external"] else "dev"
        counts = {
            "raw": sum(raw.values()),
            "unique": pool.total(),
            "program": program.total(),
            "completion": len(valid) - program.total(),
            "invalid": len(choices) - len(valid),
            "slots": len(choices),
            "empty_pool": int(not pool),
        }
        cases.append({"key": key, "split": split, **counts})
        totals.setdefault(split, Counter()).update(counts)
        for name, n in sorted(raw.items()):
            families.append(
                {
                    "key": key,
                    "split": split,
                    "generator": name,
                    "raw": n,
                    "unique": pool[name],
                    "program": program[name],
                }
            )

    out.mkdir()
    for file, rows, columns in (
        (
            "cases",
            cases,
            [
                "key",
                "split",
                "raw",
                "unique",
                "program",
                "completion",
                "invalid",
                "slots",
                "empty_pool",
            ],
        ),
        (
            "families",
            families,
            ["key", "split", "generator", "raw", "unique", "program"],
        ),
    ):
        with (out / (file + ".tsv")).open("x") as f:
            writer = csv.DictWriter(
                f, fieldnames=columns, delimiter="\t", lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
    write_json(out / "totals.json", totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "panel",
        type=Path,
        help="fresh output of ecgc_joint_20261216/panel.py with origins.json",
    )
    parser.add_argument("out", type=Path)
    opts = parser.parse_args()
    summarize(opts.panel, opts.out)


if __name__ == "__main__":
    main()
