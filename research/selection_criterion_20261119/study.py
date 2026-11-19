"""Compare selection rules on the same frozen evidence pairs."""

import argparse
import csv
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path
from runpy import run_path

BASE = "same_operation_and_source_connections"
DECLARATION = "declared_member"
BUDGETS = (1, 5, 10)


def read(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as stream:
            return json.load(stream)
    return json.loads(path.read_bytes())


def write(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def identity(pair):
    return pair["complete_identity"]


def by_size(pair):
    return pair["bytes"], pair["A"], pair["B"], identity(pair)


def by_test(pairs):
    groups = defaultdict(dict)
    for pair in pairs:
        groups[tuple(pair["host"])][identity(pair)] = pair
    return [sorted(group.values(), key=by_size) for group in groups.values()]


def by_round(queues):
    offers = [(rank, by_size(pair), pair)
              for queue in queues for rank, pair in enumerate(queue)]
    return [pair for _, _, pair in sorted(offers, key=lambda row: row[:2])]


def take(pairs, *, unique_supplement=True):
    result, endpoints, used = [], set(), set()
    for pair in pairs:
        a, b = pair["A"], pair["B"]
        key = frozenset((a, b))
        if key in endpoints or (unique_supplement and b in used):
            continue
        endpoints.add(key)
        used.add(b)
        result.append(identity(pair))
        if len(result) == BUDGETS[-1]:
            break
    return result


def select_orders(base, extra, canonical):
    queues = by_test(extra)
    production = by_round([base, *queues])
    assert take(production) == canonical
    all_pairs = [*base, *extra]
    size_members = take(by_round([sorted(base, key=by_size), *queues]))
    # Hold the membership of the size control fixed and restore the usual
    # ordering. This separates which pairs were selected from when they appear.
    keep = set(size_members)
    size_reranked = take(by_round([
        [pair for pair in base if identity(pair) in keep],
        *by_test(pair for pair in extra if identity(pair) in keep),
    ]))
    assert set(size_reranked) == keep
    return {
        "current": canonical,
        "base_order_by_size": size_members,
        "size_membership_current_order": size_reranked,
        "one_extra_queue": take(by_round([base, sorted(extra, key=by_size)])),
        "allow_repeated_B": take(production, unique_supplement=False),
        "one_queue_per_test": take(by_round(by_test(all_pairs))),
        "shortest_first": take(sorted(all_pairs, key=by_size)),
        "base_first": take([*base, *by_round(queues)]),
    }


def read_proofs(run, new_review, extra_proofs):
    matrices = read(run / "comparison/proofs_by_arm.json")
    index = {}
    records = {}
    for row in matrices["current"]:
        records[row["family"]] = row
        index[row["family"]] = {p["package"] for p in row["proofs"]}
    for row in matrices["previous"]:
        index[row["family"]].update(p["package"] for p in row["proofs"])
    # This frozen follow-up reviews only the single remaining family of each case.
    remaining = defaultdict(list)
    for row in matrices["current"]:
        if not row["proofs"]:
            remaining[row["case"]].append(row["family"])
    for row in read(new_review):
        if row["sufficient"]:
            family, = remaining[row["case"]]
            index[family].add(row["complete_identity"])
    if extra_proofs is not None:
        for row in read(extra_proofs):
            if row["sufficient"]:
                index[row["family"]].add(row["complete_identity"])
    return records, index


def first_rank(pairs, known):
    return next((rank for rank, candidate in enumerate(pairs, 1)
                 if candidate in known), None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--additional-reviews", type=Path)
    args = parser.parse_args()
    root = args.run / "cohort/cases"
    production_select = run_path(str(args.run / "code/src/eviweave/material_rank_fusion.py"))[
        "select_evidence_combinations"
    ]
    cases = sorted(root.iterdir())
    rows = {}
    selected, classified, counts, kinds = {}, {}, Counter(), Counter()
    for trial in cases:
        case = trial.name
        folder = trial / "portfolio/cases" / case
        rankings = read(folder / "rankings.json")
        choices = read(folder / "choices.json")
        base = rankings[BASE]
        extra = [pair for origin, queue in rankings.items() if origin != BASE for pair in queue]
        assert production_select(base, extra) == choices, case
        canonical = list(map(identity, choices))
        selected[case] = select_orders(base, extra, canonical)
        pool = {identity(pair): pair for pair in [*base, *extra]}
        rows[case] = pool
        base_ids, extra_ids = set(map(identity, base)), set(map(identity, extra))
        classified[case] = {
            "all": len(pool), "base": len(base_ids), "additional": len(extra_ids - base_ids),
            "source_declaration": len({identity(p) for p in rankings.get(DECLARATION, ())}),
            "both_base_and_additional": len(base_ids & extra_ids),
            "distinct_B": len({p["B"] for p in pool.values()}),
        }
        counts.update(classified[case])
        inventory = {
            p["id"]: p["kind"]
            for p in read(trial / "native/cases" / case / "program_inventory.json.gz")
        }
        kinds.update(inventory[p["B"]] for p in base)
    assert len(cases) == 88 and counts["all"] == 1023
    arms = tuple(next(iter(selected.values())))

    # Read evaluation only after all selection orders are determined.
    records, proofs = read_proofs(args.run, args.review, args.additional_reviews)
    assert len(records) == 132
    per_gap, ranks = [], {}
    for family, row in records.items():
        case = row["case"]
        known = proofs[family] & rows[case].keys()
        ranks[family] = {arm: first_rank(selected[case][arm], known) for arm in arms}
        per_gap.append({
            "case": case, "family": family, "classification": row["classification"],
            "known_in_pool": len(known), **ranks[family],
        })
    status = {
        arm: {cutoff: {r["family"] for r in per_gap if r[arm] is not None and r[arm] <= cutoff}
              for cutoff in BUDGETS} for arm in arms
    }
    new_to_current = {
        c: sorted({p for arm in arms for p in selected[c][arm]} - set(selected[c]["current"]))
        for c in selected
    }
    summary = {
        "trajectories": len(cases), "gaps": len(records), "pool": dict(counts),
        "base_B_kind": dict(kinds),
        "trajectories_with_more_than_ten_candidates": sum(row["all"] > 10 for row in classified.values()),
        "trajectories_with_repeated_B": sum(row["all"] > row["distinct_B"] for row in classified.values()),
        "known_gaps_in_pool": sum(bool(row["known_in_pool"]) for row in per_gap),
        "arms": {},
    }
    for arm in arms:
        final = status[arm][10]
        summary["arms"][arm] = {
            "selected": sum(len(p[arm]) for p in selected.values()),
            "bytes": sum(rows[case][p]["bytes"] for case in selected for p in selected[case][arm]),
            "proofs_by_budget": {n: len(status[arm][n]) for n in BUDGETS},
            "confirmed_combined_scenarios_by_budget": {
                n: sum(records[f]["classification"] == "untested_interaction" for f in status[arm][n])
                for n in BUDGETS
            },
            "changed_memberships": [
                case for case, ar in selected.items() if set(ar[arm]) != set(ar["current"])
            ],
            "changed_order": [case for case, ar in selected.items() if ar[arm] != ar["current"]],
            "gained_at_10": sorted(final - status["current"][10]),
            "lost_at_10": sorted(status["current"][10] - final),
            "S023_G3_rank": ranks["S023/G3"][arm],
        }
    published = read(args.run / "comparison/summary.json")["current"]["scores"]
    for budget in BUDGETS:
        assert sum(any(p["rank"] <= budget for p in row["proofs"])
                   for row in records.values()) == published[str(budget)]["sufficient"]
    summary["published_ranking_review"] = {n: published[str(n)]["sufficient"] for n in BUDGETS}
    args.out.mkdir()
    write(args.out / "summary.json", summary)
    write(args.out / "candidate_counts.json", classified)
    write(args.out / "orders.json", selected)
    write(args.out / "new_to_selection.json", {c: ids for c, ids in new_to_current.items() if ids})
    with (args.out / "per_gap.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(per_gap[0]))
        writer.writeheader()
        writer.writerows(per_gap)
    for arm, row in summary["arms"].items():
        print(arm, row["proofs_by_budget"], row["S023_G3_rank"], len(row["changed_memberships"]))


if __name__ == "__main__":
    main()
