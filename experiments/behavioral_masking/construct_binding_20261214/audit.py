"""Audit explicit input/read provenance after scoring, without assigning causal credit."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save


def bindings(run, representatives):
    for sid, representative in representatives.items():
        folder = run / "plan/cases" / sid
        ev = read_json(folder / "evidence.json")
        if ev["cross"] != "grounded_reuse":
            raise ValueError(f"{sid}: expected explicit source roles")
        planned = read_json(folder / "selection.json")
        fixed = len(ev["changes"])
        # Preserve ranks even for invalid plans. They consume a slot but
        # cannot be counted as a citation or as an executed comparison.
        for item in planned[fixed:]:
            if "invalid" in item:
                continue
            rank = item["rank"]
            roles = defaultdict(set)
            for row in item["basis"]:
                tag, fields = row["use"].split(" for ")
                for field in fields.split(", "):
                    roles[field].add(tag)
            variant, read = roles["variant"], roles["read"]
            # Separate cross-fragment borrowing from borrowing the other
            # endpoint of a particular upstream pair. Both are syntactic.
            opposite = any(
                f"P{n}.{i}" in read and f"P{n}.{j}" in variant
                for n in item["pair_ranks"]
                for i, j in ("AB", "BA")
            )
            yield {
                "case": sid,
                "slot": rank,
                "representative": int(rank == representative),
                "read_sources": " ".join(sorted(read)),
                "variant_sources": " ".join(sorted(variant)),
                "cites_read": int(bool(read)),
                "cites_variant": int(bool(variant)),
                "read_has_another_source": int(bool(variant and read - variant)),
                "opposite_sides": int(opposite),
                "cites_edit": int(bool(item["checks"])),
                "cross_pair": int(len(item["pair_ranks"]) > 1),
            }


def assess(run, score, out):
    plan = read_json(run / "plan/plan.json")
    with score.open() as stream:
        representatives = {
            row["case"]: int(row["slot_rank"]) if row["judgment"] == "direct" else 0
            for row in csv.DictReader(stream, delimiter="\t")
        }
    if sorted(representatives) != sorted(plan["cases"]):
        raise ValueError("Missing case judgments")
    slots = list(bindings(run, representatives))
    counts = {}
    for group in ("planned", "direct_representative"):
        totals = Counter()
        for row in slots:
            if group == "planned" or row["representative"]:
                totals["slots"] += 1
                totals.update(
                    {
                        k: v
                        for k, v in row.items()
                        if type(v) is int and k not in ("slot", "representative")
                    }
                )
        counts[group] = dict(totals)
    out.mkdir(parents=True)
    save(out / "slots.tsv", slots)
    write_json(out / "summary.json", counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    assess(args.run, args.evidence, args.out)
