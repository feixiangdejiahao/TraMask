"""Join frozen family evidence to the precise 37 Construct deliveries, never by rank across runs."""

import argparse
import csv
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.material_rank_fusion import select_evidence_combinations
from eviweave.usage_projection import project_uses
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import TOP, archive
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM as BASE

OLD = BASE / "20261213_construct_upstream_audit_r01"
TRACE = BASE / "20261213_construct_contrast_r02/plan/cases"
SEMANTIC = BASE / "20261128_semantic_evidence_selection_r01"


def csv_rows(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def inputs(sid):
    source = TOP / sid / "portfolio/cases" / sid
    ranks = read_json(source / "rankings.json")
    ids = {p["complete_identity"] for rows in ranks.values() for p in rows}
    classic = ranks.pop("same_operation_and_source_connections")
    chosen = select_evidence_combinations(
        classic, [p for rows in ranks.values() for p in rows]
    )
    if chosen != read_json(source / "choices.json"):
        raise ValueError(f"{sid} changed ranking")
    folder = TRACE / sid
    delivered = read_json(folder / "evidence.json")["pairs"]
    if (
        redact(project_uses(delivered, {}))
        not in read_json(folder / "trace/request.json")["messages"][1]["content"]
    ):
        raise ValueError(f"{sid} changed Trace excerpt")
    return (
        ids,
        chosen,
        archive(source / "packages.json.gz"),
        {p["rank"]: p for p in delivered},
    )


def inspect():
    ds = {
        g["gap"]: g
        for g in csv_rows(BASE / "20261126_final_test_baseline_n88_r02/per_gap.csv")
    }
    gaps = csv_rows(BASE / "20261117_gap_distribution_n88_r02/per_family.csv")
    latest = {
        (r["case"], r["family"]): r
        for r in read_rows(SEMANTIC / "evaluation/per_gap.tsv")
    }
    proofs = read_json(
        BASE / "20261119_validation_scenario_ranking_n88_r01/known_proofs.json"
    )
    archived = {
        r["family"]: r for r in read_json(TOP.parent.parent / "assessment/matrix.json")
    }
    audit = read_rows(OLD / "audit/cases.tsv")
    prev = {(r["case"], int(r["p"])): r for r in read_rows(OLD / "audit/pairs.tsv")}
    ops = {(r["case"], int(r["p"])): r for r in read_rows(OLD / "origin/origin.tsv")}
    cases, families, pairs = [], [], []
    for task in audit:
        sid = task["case"]
        pool, choices, packages, delivery = inputs(sid)
        revised = SEMANTIC / "verified" / sid
        later = read_json(revised / "choices.json")
        ids = [c["complete_identity"] for c in choices]
        later_ids = [c["complete_identity"] for c in later]
        grounds = {}
        for row in gaps:
            if row["case"] != sid:
                continue
            key = row["family"]
            known = {p["identity"] for p in proofs[key]}
            ph = latest[sid, key.split("/")[1]]
            if (
                ph["experimental_first_confirmed_rank"]
                and later_ids[int(ph["experimental_first_confirmed_rank"]) - 1]
                != ph["experimental_first_confirmed_pair"]
            ):
                raise ValueError(f"{key} November 28 identity")
            ranks = [i for i, item in enumerate(ids, 1) if item in known]
            if (
                ds[key]["full_rank"] != (str(ranks[0]) if ranks else "")
                or row["classification"] != ds[key]["class"]
            ):
                raise ValueError(f"{key} inconsistent with page 07")
            initial = archived[key]["proofs"]
            if any(ids[p["rank"] - 1] != p["package"] for p in initial):
                raise ValueError(f"{key} historical identity")
            grounds[key] = ranks
            families.append(
                {
                    "case": sid,
                    "family": key,
                    "title": row["title"],
                    "classification": row["classification"],
                    "failed_tests": int(row["linked_failed_tests"]),
                    "nov19": min((p["rank"] for p in initial), default=""),
                    "page07": ds[key]["full_rank"],
                    "nov28": ph["experimental_first_confirmed_rank"],
                    "repo": ds[key]["repo_rank"],
                    "matched_ranks": " ".join(map(str, ranks)),
                    "confirmed_outside": len((pool - set(ids)) & known),
                }
            )
        seen = []
        for item in choices:
            rank = item["rank"]
            ident = item["complete_identity"]
            supporting = " ".join(k for k, v in grounds.items() if rank in v)
            entry = {
                "case": sid,
                "rank": rank,
                "identity": ident,
                "support": supporting,
                "delivered": int(rank in delivery),
            }
            if rank in delivery:
                doc = delivery[rank]
                prior = prev[sid, rank]
                profile = ops[sid, rank]
                before = packages[ident]
                shortened = any(
                    src["text"] != doc[side]["text"]
                    for side, src in zip("AB", before, strict=True)
                )
                attachments = any(doc[k]["excerpts"] for k in "AB")
                excerpt = any(len(doc[k]["text"]) > 2600 for k in "AB")
                entry.update(
                    earlier_projection=int(shortened),
                    excerpts_omitted=int(attachments),
                    head_tail=int(excerpt),
                    any_loss=int(shortened or attachments or excerpt),
                    gap=int(prior["gap"]),
                    hint=prior["hint"],
                    both=int(profile["both_profiles"]) > 0,
                )
                seen.append(entry)
            else:
                entry.update(
                    earlier_projection="",
                    excerpts_omitted="",
                    head_tail="",
                    any_loss="",
                    gap="",
                    hint="",
                    both="",
                )
            pairs.append(entry)

        def bodies(pkgs):
            return {
                tuple((p["path"], p["text"]) for p in pair) for pair in pkgs.values()
            }

        cases.append(
            {
                "case": sid,
                "registered": len(grounds),
                "supported": sum(bool(v) for v in grounds.values()),
                "strict": int(task["level"] == "2"),
                "trace": task["trace"],
                "direct": task["contrast2"],
                "nominated": len(pool),
                "selected": len(choices),
                "delivered": len(seen),
                "identical_order": int(ids == later_ids),
                "same_ids": len(set(ids) & set(later_ids)),
                "new_main_texts": len(
                    bodies(archive(revised / "packages.json.gz")) - bodies(packages)
                ),
                "supported_pairs": sum(bool(e["support"]) for e in seen),
            }
        )
    return cases, families, pairs


def budgets(families):
    totals = []
    for arm in ("nov19", "page07", "nov28", "repo"):
        for subset in ("all", "untested_interaction"):
            rows = [
                r for r in families if subset == "all" or r["classification"] == subset
            ]
            for k in (1, 5, 10):
                yes = [r for r in rows if r[arm] and int(r[arm]) <= k]
                totals.append(
                    {
                        "source": arm,
                        "subset": subset,
                        "k": k,
                        "gaps": len(rows),
                        "covered": len(yes),
                        "tasks": len({r["case"] for r in rows}),
                        "any_task": len({r["case"] for r in yes}),
                        "all_task": len(
                            {r["case"] for r in rows}
                            - {r["case"] for r in rows if r not in yes}
                        ),
                    }
                )
    return totals


def order_control(cases, pairs):
    # Negative control. Stable promotion uses origin data alone, never family annotations.
    out = []
    for variant in ("as_sent", "both_first", "both_only"):
        ordered = []
        for case in cases:
            local = [r for r in pairs if r["case"] == case["case"] and r["delivered"]]
            if variant == "both_first":
                local.sort(key=lambda r: not r["both"])
            if variant == "both_only":
                local = [r for r in local if r["both"]]
            ordered.append(local)
        for k in (1, 3, 5, 10):
            keep = [r for group in ordered for r in group[:k]]
            out.append(
                {
                    "arm": variant,
                    "k": k,
                    "selected": len(keep),
                    "families": len({g for r in keep for g in r["support"].split()}),
                    "tasks": len({r["case"] for r in keep if r["support"]}),
                    "strict_tasks": len({r["case"] for r in keep if r["gap"] == 2}),
                }
            )
    return out


def report(out):
    cases, families, pairs = inspect()
    out.mkdir(parents=True)
    for name, rows in [
        ("cases", cases),
        ("families", families),
        ("pairs", pairs),
        ("coverage", budgets(families)),
        ("priority", order_control(cases, pairs)),
    ]:
        table(out / (name + ".tsv"), rows)
    delivered = [p for p in pairs if p["delivered"]]
    difference = [r["case"] for r in cases if r["supported"] and not r["strict"]]

    def stats(rows):
        return dict(
            pairs=len(rows),
            tasks=len({r["case"] for r in rows}),
            strict=Counter(r["gap"] for r in rows),
            **{
                k: [sum(r[k] for r in rows), len({r["case"] for r in rows if r[k]})]
                for k in [
                    "earlier_projection",
                    "excerpts_omitted",
                    "head_tail",
                    "any_loss",
                ]
            },
        )

    summary = {
        "n": len(cases),
        "failed_links": sum(f["failed_tests"] for f in families),
        "known_outside": sum(f["confirmed_outside"] for f in families),
        "no_registration": [r["case"] for r in cases if not r["registered"]],
        "only_historical": difference,
        "strict_unregistered": [
            r["case"] for r in cases if r["strict"] and not r["registered"]
        ],
        "totals": {
            k: sum(c[k] for c in cases)
            for k in (
                "nominated",
                "selected",
                "delivered",
                "identical_order",
                "same_ids",
                "new_main_texts",
                "strict",
                "supported_pairs",
            )
        },
        "all_pairs": stats(delivered),
        "confirmed": stats([p for p in delivered if p["support"]]),
        "difference": stats(
            [p for p in delivered if p["support"] and p["case"] in difference]
        ),
    }
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    report(parser.parse_args().out)
