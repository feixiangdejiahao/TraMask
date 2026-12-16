"""Compare independently scored portfolios. Never select probes across runs."""

import argparse
import csv
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.cross_version import (
    BASE,
    labels,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table


def input_counts(root, results):
    """A probe is a program. Count its explicit D0 rows separately from executions."""
    with (root / "rows/probes.tsv").open() as stream:
        sizes = {
            row["evidence_id"]: len(row["D0"].split(",")) if row["D0"] else 0
            for row in csv.DictReader(stream, delimiter="\t")
        }
    direct = [
        sizes[row["evidence_id"]]
        for row in results.values()
        if row["judgment"] == "direct"
    ]
    return {
        "total_rows": sum(sizes.values()),
        "probes_without_rows": sum(n == 0 for n in sizes.values()),
        "median_rows": median(sizes.values()),
        "max_rows": max(sizes.values()),
        "representative_rows": sum(direct),
    }


def profile(root, results, baseline):
    counts = Counter()
    for sid, score in results.items():
        folder = root / "plan/cases" / sid
        links = read_json(folder / "evidence.json")["relations"]
        original = read_json(baseline / "plan/cases" / sid / "evidence.json")[
            "relations"
        ]
        extra = [text.count(" | also reads ") for text in links.values()]
        counts.update(
            cases_with_more_reads=int(any(extra)),
            pairs_with_more_reads=sum(bool(n) for n in extra),
            additional_read_mentions=sum(extra),
            pairs_with_fewer_arrows=sum(
                links[k].count(" <- donor ") < value.count(" <- donor ")
                for k, value in original.items()
            ),
        )
        slots = read_json(folder / "selection.json")
        valid = [slot for slot in slots if "invalid" not in slot]
        counts.update(
            {
                "plans": len(valid),
                "one_pair": sum(len(x["pair_ranks"]) == 1 for x in valid),
                "multiple_pairs": sum(len(x["pair_ranks"]) > 1 for x in valid),
                "no_pair": sum(not x["pair_ranks"] for x in valid),
                "history": sum(bool(x["checks"]) for x in valid),
                "fixed": sum(x["change"].startswith("FIXED CHANGE:") for x in valid),
            }
        )
        if score["judgment"] == "direct":
            item = slots[int(score["slot_rank"]) - 1]
            counts["hits_in_fixed_slots"] += int(
                item["change"].startswith("FIXED CHANGE:")
            )
            counts["representatives_using_pair"] += int(bool(item["pair_ranks"]))
    return counts


def compare(runs, out):
    controls = {
        "B": BASE / "20261213_construct_cross_b_r01",
        "Live": BASE / "20261213_construct_live_r01",
    }
    roots = {**controls, **{p.name.rsplit("_", 1)[1]: p for p in runs}}
    data = {k: labels(root / "score") for k, root in roots.items()}
    cases = []
    for sid in data["B"]:
        row = {"case": sid}
        for tag, records in data.items():
            r = records[sid]
            row.update(
                {
                    f"{tag}_{k}": r[k]
                    for k in ["judgment", "comparison", "slot_rank", "mechanism"]
                }
            )
        cases.append(row)
    summary = {}
    for tag, root in roots.items():
        results = data[tag]
        hits = {sid for sid, x in results.items() if x["judgment"] == "direct"}
        info = {
            "run": str(root),
            "judgments": Counter(x["judgment"] for x in results.values()),
            "direct_reference": Counter(results[sid]["comparison"] for sid in hits),
            "tokens": read_json(root / "cost/budget.json")["usage"]["total_tokens"],
            "mean_s": read_json(root / "timing/summary.json")["mean_with_shared_s"],
        }
        if tag not in controls:
            info["allocation"] = profile(root, results, controls["B"])
            info["inputs"] = input_counts(root, results)
            verification = read_json(root / "verification/summary.json")
            info["requests_without_usage"] = verification["requests_without_usage"]
            info["attempts"] = verification["attempts"]
            info["admitted"] = verification["admitted"]
            info["max_attempts_per_case"] = verification["max_attempts_per_case"]
            info["meets_30_with_10"] = (
                len(hits) >= 30
                and verification["max_slots_per_case"] <= 10
                and verification["max_attempts_per_case"] <= 10
            )
            for control in controls:
                baseline = {
                    sid for sid, x in data[control].items() if x["judgment"] == "direct"
                }
                info[control] = {
                    "added": sorted(hits - baseline),
                    "lost": sorted(baseline - hits),
                }
        summary[tag] = info
    out.mkdir(parents=True)
    table(out / "cases.tsv", cases)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("runs", nargs="+", type=Path)
    args = parser.parse_args()
    compare(args.runs, args.out)
