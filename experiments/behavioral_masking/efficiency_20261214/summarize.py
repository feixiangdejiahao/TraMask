"""Verify all audited cases and compare elapsed CPU across independent runs."""

import argparse
import csv
from pathlib import Path
from statistics import median

from compare import verify

from eviweave.artifacts import write_json


def summarise(table, pairs, single, before, after, out):
    with table.open() as file:
        cases = [r["case"] for r in csv.DictReader(file, delimiter="\t")]
    results = {}
    for sid in cases:
        a, b, counts = (
            verify(before, after)
            if sid == single
            else verify(pairs / sid / "before", pairs / sid / "after")
        )
        stats = {
            key: [g["cpu_s"], b["inclusive"][key]["cpu_s"]]
            for key, g in a["inclusive"].items()
        }
        stats.update(
            parses=[sum(x["parses"].values()) for x in (a, b)],
            peak_mib=[x["peak_kib"] / 1024 for x in (a, b)],
            parse_s=[sum(x["parse_wall_s"].values()) for x in (a, b)],
        )
        results[sid] = {"counts": counts, "metrics": stats}
    summary = {}
    for metric in results[single]["metrics"]:
        data = [row["metrics"][metric] for row in results.values()]
        left, right = zip(*data, strict=True)
        total = sum(left), sum(right)
        summary[metric] = {
            "sum": total,
            "fraction": total[1] / total[0] - 1,
            "faster": sum(x > y for x, y in data),
            "median_fraction": median(y / x - 1 for x, y in data if x),
        }
        print(metric, summary[metric])
    out.mkdir(parents=True)
    write_json(
        out / "summary.json",
        {"matched": len(results), "metrics": summary, "cases": results},
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("table", "pairs", "before", "after", "out"):
        cli.add_argument(field, type=Path)
    cli.add_argument("--single", required=True)
    summarise(**vars(cli.parse_args()))
