"""Compare complete runs by delivery. No union of successful probes is graded."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_cross_20261213.provenance import (
    retrospective,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import RESULTS_BM
from experiments.behavioral_masking.construct_projection_20261212.score import CASES


def rows(path):
    with path.open() as f:
        return {r["case"]: r for r in csv.DictReader(f, delimiter="\t")}


def report(runs, out):
    evidence = {arm: rows(run / "score/evidence.tsv") for arm, run in runs.items()}
    audit = {
        arm: read_json(run / "verification/summary.json") for arm, run in runs.items()
    }
    cases, summary = [], {}
    for sid in CASES:
        a, b, c = (
            read_json(runs[k] / "plan/cases" / sid / "evidence.json")
            for k in ("a", "b", "c")
        )
        if (
            not a["pairs"] == b["pairs"] == c["pairs"]
            or b["relations"] != c["relations"]
        ):
            raise ValueError(f"{sid} changed experimental inputs")
        entry = {"case": sid, "pairs": len(a["pairs"]), "linked": len(b["relations"])}
        for arm, run in runs.items():
            row = evidence[arm][sid]
            entry[arm] = row["judgment"]
            entry[arm + "_R"] = row["comparison"]
            entry[arm + "_slot"] = row["slot_rank"]
            if arm == "live":
                continue
            plan = read_json(run / "plan/cases" / sid / "selection.json")
            entry[arm + "_writers"] = sum("invalid" not in s for s in plan)
            if row["judgment"] == "direct":
                selected = plan[int(row["slot_rank"]) - 1]
                entry[arm + "_pairs"] = " ".join(map(str, selected["pair_ranks"]))
                entry[arm + "_checks"] = " ".join(map(str, selected["checks"]))
            else:
                entry[arm + "_pairs"] = entry[arm + "_checks"] = ""
        cases.append(entry)
    for k, run in runs.items():
        labels = Counter(r[k] for r in cases)
        budget = read_json(run / "score/budget.json")
        direct = [r for r in cases if r[k] == "direct"]
        if (
            budget["direct_count"] != len(direct)
            or budget["usage"]["total_tokens"] != audit[k]["tokens"]
        ):
            raise ValueError(f"{k} inconsistent score or usage")
        summary[k] = {
            "labels": labels,
            "contrast": sum(r[k + "_R"] == "contrast" for r in direct),
            "attempts": budget["native_attempts"],
            "writers": audit[k]["writers"],
            "admitted": budget["slot_counts"]["admitted"],
            "tokens": audit[k]["tokens"],
            "plan_tokens": budget["static_usage"]["total_tokens"],
            "gen_tokens": budget["generation_usage"]["total_tokens"],
            "requests": budget["usage"]["requests"],
            "missing_usage": budget["requests_without_usage"],
            "mean_with_shared_s": audit[k]["mean_with_shared_s"],
        }
        if k != "live":
            summary[k].update(
                direct_multi_pair=sum(" " in r[k + "_pairs"] for r in direct),
                direct_history=sum(bool(r[k + "_checks"]) for r in direct),
            )
    changes = {}
    for old, new in [
        ("a", "b"),
        ("b", "c"),
        ("a", "c"),
        ("live", "a"),
        ("live", "b"),
        ("live", "c"),
    ]:
        gains = [r["case"] for r in cases if r[old] != "direct" and r[new] == "direct"]
        lost = [r["case"] for r in cases if r[old] == "direct" and r[new] != "direct"]
        changes[f"{old}_to_{new}"] = {
            "gained": gains,
            "lost": lost,
            "net": len(gains) - len(lost),
        }
    out.mkdir(parents=True)
    table(out / "cases.tsv", cases)
    retrospective(runs, out)
    write_json(out / "summary.json", {"arms": summary, "changes": changes})
    print(summary, changes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("a", "b", "c", "out"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    report(
        {
            "a": args.a,
            "b": args.b,
            "c": args.c,
            "live": RESULTS_BM / "20261213_construct_live_r01",
        },
        args.out,
    )
