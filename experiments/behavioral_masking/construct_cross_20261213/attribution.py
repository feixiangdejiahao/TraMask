"""Retrospective checks on frozen representatives, isolated from construction."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_cross_20261213.compare import rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import RESULTS_BM


def review_files(directory):
    for path in sorted(directory.glob("?.tsv")):
        with path.open() as fp:
            yield from csv.DictReader(fp, delimiter="\t")


def observations(run):
    """Count reported rows without treating them as separate attempts or hits."""
    counts = Counter()
    for path in (run / "gen/cases").glob("*/frozen.json"):
        for probe in read_json(path)["probes"]:
            value = probe["delivered_graft_ev"].get("value")
            batch = value.get("rows") if isinstance(value, dict) else None
            if not isinstance(batch, list):
                counts["other_shape"] += 1
                continue
            counts["rows"] += len(batch)
            counts["max_rows"] = max(counts["max_rows"], len(batch))
            counts["ten_rows_or_more"] += len(batch) >= 10
            counts["value_as_operation"] += sum(
                isinstance(row, dict)
                and row.get("phase") == "operation"
                and "value" in row
                and row.get("error") is None
                for row in batch
            )
    return counts


def summarize(runs, review_dir, out):
    live = RESULTS_BM / "20261213_construct_live_r01"
    old = rows(live / "score/evidence.tsv")
    groups = rows(live / "comparison/cases.tsv")
    origins = list(review_files(review_dir))
    index = {(x["arm"], x["case"], x["slot"]): x for x in origins}
    if len(index) != len(origins):
        raise ValueError("Duplicate representative")
    data, summary = [], {}
    for arm, run in runs.items():
        scores = rows(run / "score/evidence.tsv")
        limits = rows(run / "verification/cases.tsv")
        links, attribution, cases = Counter(), Counter(), []
        for sid, baseline in old.items():
            score = scores[sid]
            n = int(limits[sid]["attempts"])
            fixed = bool(groups[sid]["live_fixed_slot"])
            material = read_json(run / "plan/cases" / sid / "evidence.json")
            for text in material["relations"].values():
                if "Host P" in text:
                    links["has_directed_pair"] += 1
                elif "Recorded match" in text or "Recorded edit" in text:
                    links["other_recorded"] += 1
                else:
                    links["within_or_undirected"] += 1
            review = {}
            hit = score["judgment"] == "direct"
            if hit:
                review = index.pop((arm, sid, score["slot_rank"]))
                attribution[review["origin"]] += 1
            # Live exercised every slot once. A representative beyond n says
            # nothing about other probes in that task, so this is a lower bound.
            retained = (
                baseline["judgment"] == "direct" and int(baseline["slot_rank"]) <= n
            )
            cases.append(
                {
                    "arm": arm,
                    "case": sid,
                    "attempts": n,
                    "live_fixed": int(fixed),
                    "live_direct_within_limit": int(retained),
                    "direct": int(hit),
                    "slot": score["slot_rank"] if hit else "",
                    "origin": review.get("origin", ""),
                    "why": review.get("why", ""),
                }
            )
        data.extend(cases)
        summary[arm] = {
            "links_by_text": links,
            "representative_origin": attribution,
            "live_lower_bound": sum(r["live_direct_within_limit"] for r in cases),
            "live_fixed_subset_hits": sum(r["direct"] * r["live_fixed"] for r in cases),
            "first_execution_rows": observations(run),
        }
    if index:
        raise ValueError(f"Unmatched representatives: {list(index)}")
    out.mkdir(parents=True)
    table(out / "cases.tsv", data)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("a", "b", "c", "transfer", "out"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    summarize({"a": args.a, "b": args.b, "c": args.c}, args.transfer, args.out)
