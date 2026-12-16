"""Retrospective citation audit. A matching address alone cannot establish transfer."""

import re
from collections import Counter

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import RESULTS_BM


def mentions(text):
    return set(re.findall(r"\bP[0-9]+\.[AB]\b", text))


def inspect(root):
    for path in sorted((root / "plan/cases").glob("*/selection.json")):
        evidence = read_json(path.parent / "evidence.json")
        snippets = {}
        for p in evidence["pairs"]:
            for side in "AB":
                part = p[side]
                snippets[f"P{p['rank']}.{side}"] = tuple(
                    part[k] for k in ("path", "name", "kind", "text")
                )
        raw = read_json(path.parent / "design/parsed.json")["selected"]
        for row in read_json(path):
            if "invalid" in row:
                continue
            original = raw[row["rank"] - 1]
            names = mentions(
                " ".join(
                    original[k]
                    for k in ("keep", "transfer", "control", "variant", "read")
                )
            )
            given = {f"P{i}.{side}" for i in row["pair_ranks"] for side in "AB"}
            anchor = {f"P{row['anchor']}.{side}" for side in "AB"}
            actual = {snippets[n] for n in names if n in snippets}
            aliases = {n for n, v in snippets.items() if v in actual}
            yield {
                "case": path.parent.name,
                "slot": row["rank"],
                "anchor": row["anchor"],
                "pairs": " ".join(map(str, row["pair_ranks"])),
                "names": " ".join(sorted(names)),
                "alias_names": " ".join(sorted(aliases)),
                "cross_pair": int(len(row["pair_ranks"]) > 1),
                "both_sides": int(anchor <= names),
                "both_with_alias": int(anchor <= aliases),
                "unlisted_side": int(bool(names - given)),
                "missing_snippet": int(
                    any(
                        n not in snippets
                        or snippets[n] not in {snippets[g] for g in given}
                        for n in names
                    )
                ),
                "transfer_other_pair": int(
                    bool(mentions(original["transfer"]) - anchor)
                ),
                "transfer_same_pair": int(
                    bool(mentions(original["transfer"]) & anchor)
                ),
            }


def retrospective(runs, out):
    # The bridge sheet contains several families for some cases.
    import csv

    with (RESULTS_BM / "20261213_top10_combinations_r01/families.tsv").open() as fp:
        families = [
            r for r in csv.DictReader(fp, delimiter="\t") if r["scope"] == "节选"
        ]
    data = []
    for arm, run in runs.items():
        if arm == "live":
            continue
        seen = list(inspect(run))
        table(out / f"{arm}_mentions.tsv", seen)
        matches = Counter()
        for r in families:
            sides = set(r["bridge"].split("+"))
            pairs = {k[1:].split(".")[0] for k in sides}
            relevant = [s for s in seen if s["case"] == r["case"]]
            slots = {
                "delivered_pairs": [
                    s["slot"] for s in relevant if pairs <= set(s["pairs"].split())
                ],
                "explicit": [
                    s["slot"] for s in relevant if sides <= set(s["names"].split())
                ],
                "including_alias": [
                    s["slot"]
                    for s in relevant
                    if sides <= set(s["alias_names"].split())
                ],
            }
            matches.update({k: int(bool(v)) for k, v in slots.items()})
            data.append(
                {
                    "arm": arm,
                    "case": r["case"],
                    "family": r["family"],
                    "bridge": r["bridge"],
                    **{k: " ".join(map(str, v)) for k, v in slots.items()},
                }
            )
        print(
            arm,
            len(seen),
            {k: sum(s[k] for s in seen) for k in list(seen[0])[6:]},
            matches,
        )
    table(out / "borrow.tsv", data)
