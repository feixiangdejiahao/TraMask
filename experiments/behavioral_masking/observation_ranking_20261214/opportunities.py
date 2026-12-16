"""Count possible local matches before applying the capacity and replacement rules."""

import argparse
import gzip
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import tomllib

from experiments.behavioral_masking.observation_ranking_20261214.frozen import _joins, _patterns, select
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    NAMES,
    RUN,
    read_json,
    rows,
    save,
)
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS


def inspect(row):
    model, trial = row["model_id"], row["trial"]
    p = Path(f"{RUN}_static_r02") / model / (trial + ".json.gz")
    with gzip.open(p) as stream:
        d = json.load(stream)
    repeated = Counter(
        op
        for c in d["candidates"]
        if c["B"] is not None
        for op in set(d["qualified"][c["pair_index"]]["common"])
    )
    # Count syntactic witnesses without permitting an eleventh nomination.
    patterns = [
        _patterns(p, a, set(), True)
        for p, a in zip(d["material"], d["analyses"], strict=True)
    ]
    hosts = Counter(key[0] for hs, _, _ in patterns for key in hs)
    donors = Counter(key[0] for _, ds, _ in patterns for key in ds)
    possible = Counter()
    repeated_target = Counter()
    for pair in d["qualified"]:
        if pair.get("returned_consumer_only"):
            continue
        for key, _, _ in _joins(patterns[pair["a"]], patterns[pair["b"]]):
            kind, api = key[:2]
            if api in pair["common"]:
                possible[kind] += 1
                if repeated[api] > 1:
                    repeated_target[kind] += 1
    # Only change the capacity handed to the observation step. Original
    # coverage and both views have already used the single-sided evidence.
    stock = [r for r in d["candidates"] if r["B"] is not None]
    paired = [{**r, "rank": n} for n, r in enumerate(stock, 1)]
    diagnostic = select(d["material"], d["analyses"], d["qualified"], paired)
    assert len(diagnostic) <= 10
    appended = [r["pair_index"] for r in diagnostic[len(paired) :]]
    task = d["case"]["task"]
    language = tomllib.loads((TASKS / task / "task.toml").read_text())["metadata"][
        "language"
    ]
    folder = Path(f"{RUN}_fusion_r04") / model / trial
    control = read_json(folder / "control.json")
    tr = read_json(folder / "choices.json")
    check = read_json(folder / "check.json")
    return dict(
        **row,
        task=task,
        language=language,
        paired_only_added=len(appended),
        paired_only_indices=" ".join(map(str, appended)),
        qualified=len(d["qualified"]),
        one_sided=sum(r["B"] is None for r in d["candidates"]),
        budget_full=int(len(d["candidates"]) == 10),
        order_hosts=hosts["order"],
        order_donors=donors["order"],
        joint_hosts=hosts["joint"],
        joint_donors=donors["joint"],
        order=possible["order"],
        joint=possible["joint"],
        contrast=possible["contrast"],
        order_repeated=repeated_target["order"],
        joint_repeated=repeated_target["joint"],
        final_before=len(control),
        final_after=len(tr),
        final_added=len(check["changed"]),
        final_hints=len(check["hints"]),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    names = {v: k for k, v in NAMES.items()}
    data = [
        dict(**r, model_id=names[r["model"]])
        for r in rows(Path(f"{RUN}_compare_r01/comparison.tsv"))
    ]
    with ProcessPoolExecutor(12) as pool:
        result = list(pool.map(inspect, data))
    save(args.out / "opportunities.tsv", result)
    groups = []
    for field in ("language", "budget_full", "model"):
        for value in sorted({r[field] for r in result}):
            group = [r for r in result if r[field] == value]
            groups.append(
                {
                    "field": field,
                    "value": value,
                    "n": len(group),
                    "before": sum(r["fused_old"] in {"single", "multi"} for r in group),
                    "after": sum(r["fused_new"] in {"single", "multi"} for r in group),
                    "trials_with_replacements_or_additions": sum(
                        r["final_added"] > 0 for r in group
                    ),
                    "trials_with_hints": sum(r["final_hints"] > 0 for r in group),
                }
            )
    save(args.out / "groups.tsv", groups)
