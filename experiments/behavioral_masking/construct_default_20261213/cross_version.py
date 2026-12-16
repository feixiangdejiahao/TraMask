"""Compare the same 37 adjudicated portfolios, with one label per delivery."""

import argparse
import csv
from collections import Counter
from itertools import combinations
from pathlib import Path
from statistics import mean

from experiments.behavioral_masking.construct_intervention_20261213.sources import table

BASE = Path("results/behavioral_masking")
BIND = BASE / "20261213_score_recheck_r01"
INTERVENTION = BASE / "20261213_construct_intervention_r01"


def frozen(include_default=False):
    folders = {
        "Rank": BIND / "v4/v2/ranked",
        "Prep": BIND / "v4/v2/prepared",
        "Lean": BIND / "v4/lean",
        "V4": BIND / "v4/paired",
        "R13": BIND / "r13/real/score",
        "R乱": BIND / "r13/shuffled/score",
        "R无": BIND / "r13/none/score",
        **{
            name: INTERVENTION / arm / "score"
            for name, arm in zip(
                ["I真", "I边", "I乱", "I无", "I并", "I全"],
                ["real", "unpaired", "shuffled", "none_uniform", "merged", "full"],
                strict=True,
            )
        },
        "P0": BASE / "20261213_construct_p0_n37_r02/score",
        "固定": BASE / "20261213_construct_r13_p0_fixed_n37_r01/score",
        "重做": BASE / "20261213_construct_r13_p0_replan_n37_r01/score",
        **{
            f"J{n:02d}": BASE / f"20261213_construct_joint_r{n:02d}/score"
            for n in (2, 5, 7, 8, 9, 10, 11, 12, 13, 14, 15)
        },
    }
    if include_default:
        folders["默认"] = BASE / "20261213_construct_default_r01/score"
    return folders


def labels(folder):
    with (folder / "evidence.tsv").open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    data = {r["case"]: r for r in rows}
    if len(data) != 37 or len(rows) != 37:
        raise ValueError(f"{folder}: expected 37 different submissions")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--include-default", action="store_true")
    args = parser.parse_args()
    folders = frozen(args.include_default)
    runs = {key: labels(folder) for key, folder in folders.items()}
    cases = sorted(runs["R13"])
    sets = {}
    summary = []
    for key, data in runs.items():
        counts = Counter(r["judgment"] for r in data.values())
        sets[key] = {s for s, r in data.items() if r["judgment"] == "direct"}
        summary.append(
            {
                "run": key,
                **{k: counts[k] for k in ["direct", "text_only", "miss", "unknown"]},
                "direct_with_reference": sum(
                    data[s]["comparison"] == "contrast" for s in sets[key]
                ),
                "evidence": str(folders[key] / "evidence.tsv"),
            }
        )
    pairs = []
    for a, b in combinations(sets, 2):
        lost, added = sets[a] - sets[b], sets[b] - sets[a]
        pairs.append(
            {
                "before": a,
                "after": b,
                "both": len(sets[a] & sets[b]),
                "lost": len(lost),
                "gained": len(added),
                "changed": len(lost) + len(added),
                "lost_cases": ",".join(sorted(lost)),
                "new_cases": ",".join(sorted(added)),
            }
        )
    matrix = []
    for s in cases:
        row = {k: r[s]["judgment"] for k, r in runs.items()}
        matrix.append(
            {
                "case": s,
                **row,
                "direct_total": sum(v == "direct" for v in row.values()),
                "direct_J10_J14": sum(s in sets[f"J{n}"] for n in range(10, 15)),
            }
        )
    args.out.mkdir(parents=True)
    table(args.out / "versions.tsv", summary)
    table(args.out / "paired.tsv", pairs)
    table(args.out / "cases.tsv", matrix)
    with Path("research/construct_review_20261212/recheck_r01/cases.tsv").open() as f:
        info = {r["case"]: r for r in csv.DictReader(f, delimiter="\t")}
    groups = {r["repo"] for r in info.values()}
    repos = {repo: {s for s in cases if info[s]["repo"] == repo} for repo in groups}
    split = {s for s in cases if info[s]["old_split"] == "dev"}
    table(
        args.out / "repository.tsv",
        [
            {
                "run": key,
                "repo_mean": mean(len(hits & ids) / len(ids) for ids in repos.values()),
                "development_12": len(hits & split),
                "former_holdout_25": len(hits - split),
            }
            for key, hits in sets.items()
        ],
    )
    with (BASE / "20261212_construct_r13_review_r01/details/writers.tsv").open() as f:
        writers = list(csv.DictReader(f, delimiter="\t"))
    spectrum = {}
    for key in ("r7", "r10", "r11", "r12", "r13", "r14"):
        spectrum[key] = {row["case"] for row in writers if int(row[key])}
    if spectrum["r13"] != sets["R13"]:
        raise ValueError("R13 labels disagree across the two scoring tables")
    cohorts = {
        "early": [sets[k] for k in ("Prep", "Lean", "V4", "R13")],
        "six_writers": list(spectrum.values()),
        "R13_and_P0": [sets[k] for k in ("R13", "固定", "重做")],
        "J10_J14": [sets[f"J{n}"] for n in range(10, 15)],
        "J_full": [v for k, v in sets.items() if k.startswith("J") and k != "J15"],
        "all": list(sets.values()),
    }
    table(
        args.out / "cohorts.tsv",
        [
            {
                "family": key,
                "versions": len(values),
                "min": min(map(len, values)),
                "max": max(map(len, values)),
                "always": len(set.intersection(*values)),
                "ever": len(set.union(*values)),
                "never": ",".join(sorted(set(cases) - set.union(*values))),
                "always_cases": ",".join(sorted(set.intersection(*values))),
            }
            for key, values in cohorts.items()
        ],
    )


if __name__ == "__main__":
    main()
