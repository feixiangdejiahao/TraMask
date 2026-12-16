"""Describe completed suites. Textual mentions are not evidence of execution or causation."""

import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    rows,
    save,
)


def citation_counts(text, evidence):
    sides = defaultdict(set)
    mentions = set(re.findall(r"\b(P\d+|C\d+)\b", text))
    for pair, side in re.findall(r"\b(P\d+)\.([AB])\b", text):
        sides[pair].add(side)
    pairs = {f"P{p['rank']}" for p in evidence["pairs"]} & mentions
    edits = {f"C{i + 1}" for i in range(len(evidence["check_blocks"]))} & mentions
    return {
        "pair": int(bool(pairs)),
        "multiple_pairs": int(len(pairs) > 1),
        "both_sides_explicit": int(any(len(sides[k]) == 2 for k in pairs)),
        "edit": int(bool(edits)),
        "with_argument_link": int(
            any(
                "Argument difference at " in evidence["relations"].get(k[1:], "")
                for k in pairs
            )
        ),
        "with_complement": int(
            any(int(k[1:]) in evidence.get("complements", []) for k in pairs)
        ),
    }


def assess(run, baseline, out):
    plan = read_json(run / "plan/plan.json")
    old = {r["case"]: r for r in rows(baseline / "paired.tsv")}
    scores = {r["case"]: r for r in rows(run / "score/evidence.tsv")}
    attempts = {
        (r["case"], int(r["slot_rank"])): r for r in rows(run / "score/slots.tsv")
    }
    if set(plan["cases"]) != old.keys() or old.keys() != scores.keys():
        raise ValueError("Comparison requires the same submissions")
    cases, programs = [], []
    refs = defaultdict(Counter)
    for sid in plan["cases"]:
        folder = run / "plan/cases" / sid
        evidence = read_json(folder / "evidence.json")
        planned = read_json(folder / "selection.json")
        judgment = scores[sid]
        direct = judgment["judgment"] == "direct"
        status = Counter()
        for item in planned:
            rank = item["rank"]
            state = attempts[sid, rank]["status"]
            status[state] += 1
            if "invalid" in item:
                continue
            text = item["probe"]["tested_interaction"]
            representative = direct and rank == int(judgment["slot_rank"])
            counts = citation_counts(text, evidence)
            groups = ["generated", state]
            if representative:
                groups.append("direct_representative")
            for group in groups:
                refs[group].update(programs=1, **counts)
            programs.append(
                {
                    "case": sid,
                    "slot": rank,
                    "status": state,
                    "representative": int(representative),
                    **counts,
                    "interaction": text,
                }
            )
        baseline_hit = int(old[sid]["new_direct"])
        cases.append(
            {
                "case": sid,
                "reuse_rechecked": baseline_hit,
                "judgment": judgment["judgment"],
                "reference": judgment["comparison"],
                "slot": judgment["slot_rank"],
                "difference": int(direct) - baseline_hit,
                "admitted": status["admitted"],
                "rejected": status["rejected"],
                "no_probe": status["no_probe"],
                "cause": judgment["mechanism"],
                "generation_failure": plan["failures"].get(sid, {}).get("reason", ""),
            }
        )
    out.mkdir(parents=True)
    save(out / "cases.tsv", cases)
    save(out / "programs.tsv", programs)
    write_json(
        out / "summary.json",
        {
            "gained": [c["case"] for c in cases if c["difference"] == 1],
            "lost": [c["case"] for c in cases if c["difference"] == -1],
            "mentions": dict(refs),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("rechecked", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    assess(args.run, args.rechecked, args.out)
