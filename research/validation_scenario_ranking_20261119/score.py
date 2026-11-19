"""Score material sufficiency after each scenario-based order has been fixed."""

import argparse
import csv
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

from collect_pairs import read

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "selection_criterion_20261119"))
from study import first_rank, read_proofs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("projected", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("additional", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--audit", type=Path)
    args = parser.parse_args()
    by_case = {p.stem: read(p) for p in sorted(args.projected.glob("S*.json"))}
    records, proofs = read_proofs(args.archive, args.review, args.additional)
    assert len(by_case) == 88 and len(records) == 132
    pair_count = sum(len(c["details"]) for c in by_case.values())
    assert pair_count == 1023
    reviewed = []
    if args.audit:
        for assessment in read(args.audit):
            for ident in assessment["sufficient_pairs"]:
                case, family = assessment["case"], assessment["family"]
                assert ident in by_case[case]["orders"]["assembled_novel_current_ties"]
                proofs[family].add(ident)
                reviewed.append((family, ident))
    arms = tuple(next(iter(by_case.values()))["orders"])
    counts = defaultdict(Counter)
    for c in by_case.values():
        for report in c["details"].values():
            counts[report["origin"]].update({
                "pairs": 1, "scorable_scenes": int(bool(report["scenes"])),
                "was_expressed": int(bool(report["already_expressed"])),
                "was_observed": int(bool(report["confirmed_history"])),
            })
    statuses, rows, details, proofs_by_origin = {}, [], {}, defaultdict(Counter)
    covered_by_projection, covered_in_pool = 0, 0
    for family, row in records.items():
        case = by_case[row["case"]]
        known = set(case["details"]) & proofs[family]
        modeled = {p for p in known if case["details"][p]["scenes"]}
        covered_by_projection += bool(modeled)
        covered_in_pool += bool(known)
        for ident in known:
            p = case["details"][ident]
            proofs_by_origin[p["origin"]].update({"proofs": 1, "modeled": int(bool(p["scenes"]))})
        results = {arm: first_rank(case["orders"][arm], known) for arm in arms}
        rows.append({"case": row["case"], "family": family, "classification": row["classification"],
                     "proofs_in_pool": len(known), "proofs_with_scenarios": len(modeled), **results})
        details[family] = [{"identity": p, **case["details"][p]} for p in sorted(known)]
    for arm in arms:
        statuses[arm] = {cutoff: {r["family"] for r in rows if r[arm] is not None and r[arm] <= cutoff}
                         for cutoff in (1, 5, 10)}
    gap_cases = defaultdict(set)
    for f, r in records.items():
        gap_cases[r["case"]].add(f)
    summary = {"traces": len(by_case), "pairs": pair_count,
               "traces_with_assessed_gaps": len(gap_cases), "gaps": len(records),
               "gaps_with_proof": covered_in_pool,
               "gaps_with_modeled_proof": covered_by_projection,
               "traces_with_scenarios": sum(bool(p["scenes"]) for p in by_case.values()),
               "scenes": sum(p["scenes"] for p in by_case.values()),
               "history": sum(p["history"] for p in by_case.values()),
               "named_passes": sum(p["named_passes"] for p in by_case.values()),
               "pair_proofs_added": reviewed,
               "candidate_projection": counts, "proof_projection": proofs_by_origin,
               "phase_seconds": {
                   key: {"mean": mean(c[key] for c in by_case.values()),
                         "median": median(c[key] for c in by_case.values())}
                   for key in ("projection_seconds", "selection_seconds")},
               "arms": {}}
    for arm, results in statuses.items():
        summary["arms"][arm] = {
            "coverage": {k: len(result) for k, result in results.items()},
            "traces_any": {k: sum(bool(result & families) for families in gap_cases.values())
                           for k, result in results.items()},
            "traces_all": {k: sum(families <= result for families in gap_cases.values())
                           for k, result in results.items()},
            "strict": {k: sum(records[f]["classification"] == "untested_interaction" for f in result)
                       for k, result in results.items()},
            "gained10": sorted(results[10] - statuses["current"][10]),
            "lost10": sorted(statuses["current"][10] - results[10]),
            "all_pairs": sum(len(c["orders"][arm]) for c in by_case.values()),
            "changed_sets": sum(set(c["orders"][arm]) != set(c["orders"]["current"])
                                for c in by_case.values()),
            "changed_order": sum(c["orders"][arm] != c["orders"]["current"] for c in by_case.values()),
        }
        print(arm, summary["arms"][arm]["coverage"], summary["arms"][arm]["changed_sets"])
    args.out.mkdir()
    for name, data in (("summary", summary), ("known_proofs", details)):
        with (args.out / (name + ".json")).open("x") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
    with (args.out / "per_gap.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
