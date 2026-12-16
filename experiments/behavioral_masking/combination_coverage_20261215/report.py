"""Join the external semantic review to the reprojected ranked pairs. No test scores as labels."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    rows,
    save,
)

STUDY = Path("research/combination_coverage_20261215/annotations")
RUN = Path("results/behavioral_masking/20261214_construct_binding_r05_receipts_r01")


def annotations(kind):
    return [r for group in "abc" for r in rows(STUDY / f"{group}_{kind}.tsv")]


def bind(directory):
    links = rows(directory / "links.tsv")
    labels = annotations("pairs")
    cases = annotations("cases")
    keys = [(p["case"], p["rank"]) for p in links]
    if keys != [(x["case"], x["rank"]) for x in labels] or len(set(keys)) != len(keys):
        raise ValueError("Manual review must cover each original rank exactly once")
    if [c["case"] for c in cases] != read_json(RUN / "plan/plan.json")["cases"]:
        raise ValueError("Review cohort mismatch")
    groups = defaultdict(list)
    for link, label in zip(links, labels, strict=True):
        item = {
            **label,
            **link,
            "rank": int(link["rank"]),
            "material": int(label["material"]),
        }
        if item["link"] not in ("E", "R", "H", "N", "U") or item["material"] not in (
            0,
            1,
        ):
            raise ValueError(f"Invalid pair review {label}")
        if item["link"] in ("E", "R") and not (item["material"] and item["relation"]):
            raise ValueError(f"Missing indicated experiment {label}")
        groups[item["case"]].append(item)
    result = []
    for entry in cases:
        sid = entry["case"]
        group = groups[sid]
        codes = {row["link"] for row in group}
        # Cross-pair direction and the source subset are adjudicated separately.
        cls = entry["cross_link"]
        if "U" in codes and codes != {"U"}:
            raise ValueError(f"{sid} has both known and unknown ground truth")
        if cls != "M" and cls != next(
            k for k in ("E", "R", "H", "N", "U") if k in codes
        ):
            raise ValueError(f"{sid} inconsistent strongest relation")
        supplied = {f"P{r['rank']}.{side}" for r in group for side in "AB"}
        basis = set(entry["basis"].split("+")) if entry["basis"] != "-" else set()
        if not basis <= supplied:
            raise ValueError(f"{sid}: basis outside selected sources")
        active = {int(s[1:-2]) for s in basis}
        usable = [r["rank"] for r in group if r["material"]]
        if (
            usable
            and (len(active) != 1 or not active.issubset(usable))
            or not usable
            and len(active) == 1
        ):
            raise ValueError(
                f"{sid}: single pair support disagrees with the selected witness"
            )
        kind = (
            "unknown"
            if cls == "U"
            else ("single" if usable else "multiple" if active else "missing")
        )
        result.append(
            {
                **entry,
                "material_level": kind,
                "pair_count": len(group),
                "material_ranks": " ".join(f"P{i}" for i in usable),
                "link_ranks": " ".join(
                    f"P{r['rank']}" for r in group if r["link"] in ("E", "R", "H")
                ),
                **{f"P{r['rank']}": r["link"] for r in group},
            }
        )
    return result, [p for group in groups.values() for p in group]


def summarize(cases, pairs):
    def counts(records, key):
        return dict(Counter(x[key] for x in records))

    def scope(group):
        return {
            "pairs": len(group),
            "classes": counts(group, "link"),
            "material": sum(r["material"] for r in group),
        }

    origins = sorted({p["origin"] for p in pairs})
    return {
        "cases": len(cases),
        "case_classes": counts(cases, "cross_link"),
        "case_material": counts(cases, "material_level"),
        "explicit_combination": [
            c["case"] for c in cases if c["cross_link"] in ("E", "M")
        ],
        "total": scope(pairs),
        "by_origin": {
            o: scope([r for r in pairs if r["origin"] == o]) for o in origins
        },
        "visible_host": scope([r for r in pairs if int(r["hosts_after"])]),
        "partial_or_existing_by_k": {
            k: len(
                {
                    r["case"]
                    for r in pairs
                    if r["rank"] <= k and r["link"] in ("R", "H", "E")
                }
            )
            for k in (1, 3, 5, 8, 10)
        },
        "material_and_partial": sum(r["link"] == "H" and r["material"] for r in pairs),
    }


def main(verified, out):
    cases, pairs = bind(verified)
    summary = summarize(cases, pairs)
    out.mkdir(parents=True)
    save(out / "cases.tsv", cases)
    save(out / "pairs.tsv", pairs)
    write_json(out / "summary.json", summary)
    template = Path(__file__).with_name("matrix.html").read_text()
    payload = json.dumps(
        {"cases": cases, "pairs": pairs, "summary": summary}, ensure_ascii=False
    ).replace("<", r"\u003c")
    (out / "index.html").write_text(template.replace("__RESULTS__", payload))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("verified", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    main(args.verified, args.out)
