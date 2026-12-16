"""Separate the effects of spare capacity, general ranking and final fusion."""

import argparse
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.observation_ranking_20261214.frozen import select
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    NAMES,
    RUN,
    STUDY,
    rows,
    save,
)


def compare(item):
    trial, fusion = item
    name = next(k for k, v in NAMES.items() if v == trial["model"])
    domain = Path(f"{RUN}_static_r02") / name / (trial["trial"] + ".json.gz")
    folder = fusion / name / trial["trial"]
    with gzip.open(domain) as stream:
        d = json.load(stream)
    proposed = select(d["material"], d["analyses"], d["qualified"], d["candidates"])
    result = []
    for phase, queue, file, ranks in (
        ("before", d["candidates"], "control.json", "original"),
        ("after", proposed, "choices.json", "current"),
    ):
        selected = read_json(folder / file)
        current = [(r["A"], r["B"]) for r in selected]
        raw = [(r["A"], r["B"]) for r in queue if r["B"] is not None]
        new = {x for pair in current for x in pair}
        old = {x for pair in raw for x in pair}
        supporting = [raw[int(i) - 1] for i in trial[ranks].split(",") if i]
        result.append(
            {
                "model": trial["model"],
                "trial": trial["trial"],
                "phase": phase,
                "general": trial[phase],
                "same_pairs": int(set(current) == set(raw)),
                "raw_count": len(raw),
                "final_count": len(current),
                "removed": " ".join(sorted(old - new)),
                "added": " ".join(sorted(new - old)),
                "matched": ",".join(
                    str(current.index(p) + 1) if p in current else "-"
                    for p in supporting
                ),
            }
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("fusion", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    manual = rows(args.evaluation / "manual.tsv")
    clear = [m for m in manual if m["status"] == "clear"]
    with ProcessPoolExecutor(10) as pool:
        checks = [
            r
            for pair in pool.map(compare, [(m, args.fusion) for m in clear])
            for r in pair
        ]
    save(args.out / "projection.tsv", checks)

    def key(row):
        return row["model"], row["trial"]

    fused = {key(r): r for r in rows(STUDY / "fusion.tsv")}
    assert set(fused) == {key(r) for r in checks if not r["same_pairs"]}
    matched = {key(r): r["coverage"] for r in rows(STUDY / "fill.tsv")}
    by_trial = {key(r): r for r in rows(args.evaluation / "ranking.tsv")}
    assert set(matched) == {key(m) for m in manual if int(by_trial[key(m)]["added"])}
    comparison = []
    for r in clear:
        k = key(r)
        comparison.append(
            {
                "model": r["model"],
                "trial": r["trial"],
                "group": r["group"],
                "old_pairs": by_trial[k]["old_pairs"],
                "old": r["before"],
                "fill": matched[k] if k in matched else r["before"],
                "new": r["after"],
                "fused_old": fused[k]["before"] if k in fused else r["before"],
                "fused_new": fused[k]["after"] if k in fused else r["after"],
            }
        )
    save(args.out / "comparison.tsv", comparison)
