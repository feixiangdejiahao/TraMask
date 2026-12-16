"""Write a self-contained, searchable review of the frozen Top-10 instructions."""

import argparse
import json
import os
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.ecgc_all_20261215.report import ROOT, rows


def build(table, output):
    targets = {r["key"]: r for r in rows(Path(f"{ROOT}_outcomes_r03/targets.tsv"))}
    records = []
    for row in rows(table):
        rec = {
            name: row[name]
            for name in (
                "key",
                "trial",
                "model",
                "task",
                "outcome",
                "category",
                "criterion_status",
                "status",
                "grade",
                "basis",
                "rank",
                "reason",
                "blocker",
                "valid",
                "pure",
                "group",
            )
        }
        t = targets.get(row["key"])
        if t:
            rec["target"] = [
                t[k] for k in ("failed_test", "keep", "change", "read", "reason")
            ]
        if row["status"] == "ranked":
            raw = read_json(Path(row["ranking"]) / "choices.json")
            rec["choices"] = [
                {
                    k: v
                    for k, v in r.items()
                    if k
                    in (
                        "invalid",
                        "rank",
                        "host",
                        "donor",
                        "control",
                        "keep",
                        "variant",
                        "read",
                    )
                }
                | ({"source": r["path"]["origin"]} if "path" in r else {})
                for r in raw
            ]
            for field, file in (
                ("panel", "workspace.json"),
                ("ranking", "choices.json"),
            ):
                rec[field] = os.path.relpath(Path(row[field]) / file, output.parent)
        records.append(rec)
    html = Path(__file__).with_name("view.html").read_text()
    with output.open("x") as file:
        file.write(
            html.replace(
                "__ROWS__",
                json.dumps(records, ensure_ascii=False).replace("<", "\\u003c"),
            )
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("table", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    build(args.table, args.output)
