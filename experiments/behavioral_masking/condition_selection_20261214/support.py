"""Locate previously reviewed witnesses. Losing an identity requires re-reading, not an automatic negative."""

import argparse
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from experiments.behavioral_masking.condition_selection_20261214.domain import (
    NAMES,
    ROOT,
    RUN,
    read,
    read_json,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    STUDY,
    save,
)


def supports(arg):
    dname, r, changes = arg
    trial = r["trial_name"]
    model = next(k for k, v in NAMES.items() if v == dname)
    d = read(Path(f"{RUN}_static_r02") / model / (trial + ".json.gz"))
    programs = d["material"]
    candidates = {i: c for i, c in enumerate((c for c in d["candidates"] if c["B"]), 1)}
    candidates.update({int(x["rank"]): x for x in changes if x["trial"] == trial})
    assert len(candidates) == int(r["pair_count"])
    idx = {p["id"]: i for i, p in enumerate(programs)}
    cited = sorted(
        {(int(n), k) for n, k in re.findall(r"P(\d+)\.?([AB])", list(r.values())[6])}
    )
    if not cited:
        print("needs review", trial, r["ranks"], list(r.values())[6])
    return {
        "model": dname,
        "trial": trial,
        "cited": " ".join(f"{n}{k}" for n, k in cited),
        "indices": " ".join(str(idx[candidates[n][k]]) for n, k in cited),
        "programs": " ".join(candidates[n][k] for n, k in cited),
    }


def check(pilot):
    witnesses = rows(Path(f"{ROOT}_known_r01/witnesses.tsv"))
    kept = 0
    for w in witnesses:
        trial = w["trial"]
        present = {r[k] for r in read_json(pilot / (trial + ".json")) for k in "AB"}
        lost = [
            i
            for i, p in zip(w["indices"].split(), w["programs"].split(), strict=True)
            if p not in present
        ]
        if lost:
            print(
                w["model"][:2],
                trial[:28],
                "needs",
                w["indices"],
                "lost",
                " ".join(lost),
            )
        else:
            kept += 1
    print("intact", kept, "out of", len(witnesses))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path)
    p.add_argument("--pilot", type=Path)
    a = p.parse_args()
    if a.out:
        a.out.mkdir(exist_ok=False)
        changes = rows(Path(f"{RUN}_eval_r01/changes.tsv"))
        args = [
            (n, r, changes)
            for n in NAMES.values()
            for r in rows(STUDY / n / "coverage_new.tsv")
            if r["status"] == "clear" and r["coverage"] in ("single", "multi")
        ]
        with ProcessPoolExecutor(10) as pool:
            save(a.out / "witnesses.tsv", list(pool.map(supports, args)))
    if a.pilot:
        check(a.pilot)
