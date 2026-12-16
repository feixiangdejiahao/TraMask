"""Join frozen Top-10 materials to plans and scored representatives. No generation."""

import argparse
import csv
import re
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_grounded_20261214.diagnosis import (
    read_table,
    run,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.upstream_alignment_20261213.compare import (
    BASE,
    inputs,
)

ALIGN = BASE / "20261213_upstream_alignment_r01"
SCENES = BASE / "20261119_validation_scenario_ranking_n88_r01"
KS = 1, 3, 5, 10


def orders(evidence):
    """Use r01 static facts only. Keep relative order within each tier."""
    ranks = [p["rank"] for p in evidence["pairs"]]
    fixed = set(map(int, evidence["changes"]))
    read = set()
    for rank, hint in evidence["relations"].items():
        for line in hint.splitlines():
            if (
                line.startswith("Host P")
                and " may feed " in line.partition(" <- donor ")[0]
                and re.search(r" differs in [^|]*\barg\d+", line)
            ):
                read.add(int(rank))
    return {
        "original": ranks,
        "fixed": sorted(ranks, key=lambda k: k not in fixed),
        "fixed_then_argument_read": sorted(
            ranks, key=lambda k: (k not in fixed, k not in read)
        ),
    }


def numbers(ranks):
    return " ".join(map(str, sorted(ranks)))


def audit(out):
    out.mkdir(parents=True, exist_ok=False)
    by_case = defaultdict(list)
    for row in read_table(ALIGN / "pairs.tsv"):
        by_case[row["case"]].append(row)
    with (SCENES / "per_gap.csv").open() as stream:
        scenarios = {r["family"]: r for r in csv.DictReader(stream)}
    labels = read_json(SCENES / "known_proofs.json")
    scores = {}
    for i in range(1, 17):
        folder = "score_corrected" if i == 16 else "score"
        scores[i] = {r["case"]: r for r in read_table(run(i) / folder / "evidence.tsv")}
        if scores[i].keys() != by_case.keys():
            raise ValueError(f"Different cohort in r{i:02}")
    gaps = read_table(ALIGN / "families.tsv")
    families, cases, rounds, refs = [], [], [], []
    for sid, rows in by_case.items():
        pool, choices, _, delivered = inputs(sid)
        ids = [c["complete_identity"] for c in choices]
        if ids != [row["identity"] for row in rows]:
            raise ValueError(f"Different package order in {sid}")
        baseline = read_json(run(1) / "plan/cases" / sid / "evidence.json")
        variants = orders(baseline)
        supported, outside = set(), set()
        local = [row for row in gaps if row["case"] == sid]
        for gap in local:
            key = gap["family"]
            known = {r["identity"] for r in labels[key]}
            outside |= (known & pool) - set(ids)
            ranks = {i for i, p in enumerate(ids, 1) if p in known}
            supported |= ranks
            if (
                numbers(ranks) != gap["matched_ranks"]
                or scenarios[key]["current"] != gap["page07"]
            ):
                raise ValueError(f"First confirmed proof or set differs for {key}")
            positions = {
                arm: next((i for i, k in enumerate(order, 1) if k in ranks), 0)
                for arm, order in variants.items()
            }
            families.append(
                dict(
                    case=sid,
                    family=key,
                    known_P=numbers(ranks),
                    **positions,
                    assembled_all=int(scenarios[key]["assembled_all"] or 0),
                )
            )
        counts = Counter()
        for i in scores:
            folder = run(i) / "plan/cases" / sid
            evidence = read_json(folder / "evidence.json")
            if evidence["pairs"] != list(delivered.values()):
                raise ValueError(f"Different delivered fragments in r{i:02} {sid}")
            assignment = read_json(folder / "selection.json")
            valid = [q for q in assignment if "invalid" not in q]
            score = scores[i][sid]
            hit = score["judgment"] == "direct"
            winner = assignment[int(score["slot_rank"]) - 1] if hit else None
            used = set(winner["pair_ranks"]) if hit else set()
            cited = [set(q["pair_ranks"]) for q in valid]
            assigned = set().union(*cited) & supported
            slots = sum(bool(group & supported) for group in cited)
            mode = (
                ("fixed" if winner["change"].startswith("FIXED CHANGE:") else "open")
                if hit
                else ""
            )
            rounds.append(
                {
                    "case": sid,
                    "run": f"r{i:02}",
                    "valid": len(valid),
                    "confirmed_P_assigned": numbers(assigned),
                    "slots_with_confirmed_P": slots,
                    "judgment": score["judgment"],
                    "representative": mode,
                    "slot": score["slot_rank"] if hit else "",
                    "representative_P": numbers(used),
                    "mechanism": score["mechanism"],
                    "receipt": score["receipt"],
                }
            )
            counts.update(
                valid=bool(valid),
                assigned=bool(assigned),
                slots=slots,
                hits=hit,
                hit_with_assignment=bool(assigned) and hit,
                hit_citing=bool(used & supported),
            )
            if i == 1:
                first = rounds[-1]
            for k in delivered:
                refs.append(
                    {
                        "case": sid,
                        "run": f"r{i:02}",
                        "pair": k,
                        "known": int(k in supported),
                        "valid_open": int(
                            any(
                                not q["change"].startswith("FIXED CHANGE:")
                                for q in valid
                            )
                        ),
                        "open_slots": sum(
                            k in q["pair_ranks"]
                            and not q["change"].startswith("FIXED CHANGE:")
                            for q in valid
                        ),
                        "open_representative": int(mode == "open" and k in used),
                    }
                )
        cases.append(
            dict(
                case=sid,
                registered=len(local),
                known_P=numbers(supported),
                nominated=len(pool),
                selected=len(ids),
                delivered=len(delivered),
                known_outside=len(outside),
                r01=first["judgment"],
                r01_assigned_P=first["confirmed_P_assigned"],
                r01_slots=first["slots_with_confirmed_P"],
                **counts,
            )
        )
    coverage = []
    for arm in ("original", "fixed", "fixed_then_argument_read", "assembled_all"):
        for k in KS:
            retain = {f["family"] for f in families if 0 < f[arm] <= k}
            old = {f["family"] for f in families if 0 < f["original"] <= k}
            coverage.append(
                {
                    "order": arm,
                    "k": k,
                    "gaps": len(retain),
                    "cases": len({f.split("/")[0] for f in retain}),
                    "added": " ".join(sorted(retain - old)),
                    "lost": " ".join(sorted(old - retain)),
                }
            )
    ranks = []
    for k in range(1, 11):
        group = [r for r in refs if r["pair"] == k and r["valid_open"]]
        ranks.append(
            {
                "pair": k,
                "available": len(group),
                "cited": sum(bool(r["open_slots"]) for r in group),
                "slots": sum(r["open_slots"] for r in group),
                "representatives": sum(r["open_representative"] for r in group),
            }
        )
    for name, rows in (
        ("cases", cases),
        ("rounds", rounds),
        ("families", families),
        ("coverage", coverage),
        ("ranks", ranks),
        ("references", refs),
    ):
        table(out / f"{name}.tsv", rows)
    misses = [row for row in cases if row["r01"] != "direct"]
    opened = [r for r in rounds if r["representative"] == "open"]
    tail = [
        r
        for r in opened
        if r["representative_P"] and int(r["representative_P"].split()[0]) > 5
    ]
    write_json(
        out / "summary.json",
        {
            "cases": len(cases),
            "rounds": len(rounds),
            "gaps": len(gaps),
            "nominations": sum(c["nominated"] for c in cases),
            "chosen": sum(c["selected"] for c in cases),
            "delivered": sum(c["delivered"] for c in cases),
            "cases_with_surplus": sum(c["nominated"] > c["selected"] for c in cases),
            "r01_non_direct": [c["case"] for c in misses],
            "surplus_in_non_direct": [
                c["case"] for c in misses if c["nominated"] > c["selected"]
            ],
            "reached_in_other_runs": [c["case"] for c in misses if c["hits"]],
            "r01_citing_known": sum(bool(c["r01_assigned_P"]) for c in cases),
            "open_representatives": len(opened),
            "open_without_P": sum(not r["representative_P"] for r in opened),
            "open_tail_only": len(tail),
            "tail_cases": sorted({r["case"] for r in tail}),
            "r01_tail_only": [r["case"] for r in tail if r["run"] == "r01"],
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    audit(parser.parse_args().out)
