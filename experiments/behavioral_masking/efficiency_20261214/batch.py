"""Run independent before/after processes for each audited repository manifest."""

import argparse
import csv
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json


def batch(table, before, after, out, skip, workers):
    with table.open() as stream:
        rows = [
            r for r in csv.DictReader(stream, delimiter="\t") if r["case"] not in skip
        ]

    def priority(r):
        report = Path(r["selection"]) / "audit.json"
        return read_json(report)["seconds"] if report.exists() else float("inf")

    rows.sort(key=priority, reverse=True)
    out.mkdir(parents=True)

    def measure(job):
        row, version, src = job
        dest = out / row["case"] / version
        env = dict(
            os.environ,
            PYTHONPATH=str(src.resolve()),
            PYTHONDONTWRITEBYTECODE="1",
            PYTHONHASHSEED="0",
        )
        with (out / f"{row['case']}_{version}.log").open("w") as f:
            subprocess.run(
                [
                    sys.executable,
                    str(Path(__file__).with_name("profile_materials.py")),
                    row["manifest"],
                    str(dest),
                ],
                stdout=f,
                stderr=subprocess.STDOUT,
                env=env,
                check=True,
            )
        print(
            dest,
            read_json(dest / "timings.json")["inclusive"]["write_combinations"][
                "cpu_s"
            ],
            flush=True,
        )

    jobs = [
        (r, v, src) for r in rows for v, src in (("before", before), ("after", after))
    ]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(measure, jobs))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("table", "before", "after", "out"):
        cli.add_argument(field, type=Path)
    cli.add_argument("--skip", nargs="*", default=[])
    cli.add_argument("--workers", type=int, default=8)
    batch(**vars(cli.parse_args()))
