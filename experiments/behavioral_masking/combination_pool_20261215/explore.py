"""Build an offline comparison of all ranked prompts and frozen execution notes."""

import csv
import json
from pathlib import Path
from collections import defaultdict
from report import ROOT, METHODS

DATA = ROOT / "20261215_combination_pool_report_r02"
OLD = ROOT / "20261215_combination_coverage_r01"
SCORES = ROOT / "20261214_construct_binding_recheck_r02/r05-score/evidence.tsv"


def rows(path):
    with path.open() as f:
        yield from csv.DictReader(f, delimiter="\t")


def main():
    inventory = {r["sid"]: r for r in rows(DATA / "cases.tsv")}
    scored = {r["case"]: r for r in rows(SCORES)}
    by_sid = defaultdict(lambda: defaultdict(list))
    for row in rows(DATA / "pairs.tsv"):
        by_sid[row["case"]][row["order"]].append(row)
    for row in rows(OLD / "pairs.tsv"):
        if row["case"] == "S062":
            by_sid["S062"]["final"].append(row)
    cases = []
    for row in rows(OLD / "cases.tsv"):
        sid = row["case"]
        results = by_sid[sid]
        if sid != "S062":
            assert results.keys() == set(METHODS)
        cases.append(
            dict(
                id=sid,
                problem=row["mechanism"],
                meta=inventory.get(sid),
                outcome=scored[sid],
                runs=results,
            )
        )
    assert len(cases) == 37
    obj = dict(
        cases=cases, stats=json.loads((DATA / "summary.json").read_text())["orders"]
    )
    body = (
        Path(__file__)
        .with_name("explore.html")
        .read_text()
        .replace(
            "/*DATA*/",
            json.dumps(obj, ensure_ascii=False, separators=(",", ":")).replace(
                "<", "\\u003c"
            ),
        )
    )
    with (DATA / "index.html").open("x") as f:
        f.write(body)


if __name__ == "__main__":
    main()
