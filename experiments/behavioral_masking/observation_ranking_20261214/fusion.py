"""Check semantic fusion on all assessed trials and every changed static offer."""

import argparse
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    NAMES,
    RUN,
    rows,
    save,
)
from experiments.behavioral_masking.observation_ranking_20261214.semantic import (
    historical_search,
    write_check,
)
from experiments.behavioral_masking.observation_ranking_20261214.static import recover
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS


def check(file, out, ts, changes):
    with gzip.open(file) as stream:
        data = json.load(stream)
    case = data["case"]
    folder = out / case["model"] / case["trial"]
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    patch = Path(case["patch"]).read_text()
    agent, stock, sources, hashes, _ = recover(data)
    result, snapshot = historical_search(
        agent, stock, sources, hashes, [], issue, patch, folder, ts
    )
    before, after, changed, hinted = write_check(folder, result, snapshot, issue)
    assert before <= 10 and after <= 10

    def find(row, choices):
        return next(
            (p["rank"] for p in choices if all(p[k] == row[k] for k in "AB")),
            None,
        )

    control = read_json(folder / "control.json")
    checks = []
    for row in changes:
        rank = find(row, result["choices"])
        checks.append(
            {
                "model": row["model"],
                "trial": row["trial"],
                "action": row["action"],
                "static_rank": row["rank"],
                "control_count": before,
                "current_count": after,
                "control_rank": find(row, control),
                "current_rank": rank,
                "added": int(rank in changed),
                "hint": int(str(rank) in hinted),
            }
        )
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--typescript", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    trials = Path(f"{RUN}_trials_r01")
    changes = {
        (row["model"], row["trial"]): [] for row in rows(args.evaluation / "manual.tsv")
    }
    for row in rows(args.evaluation / "changes.tsv"):
        changes.setdefault((row["model"], row["trial"]), []).append(row)
    with ProcessPoolExecutor(16) as pool:
        jobs = []
        for trial in read_json(trials / "trials.json"):
            key = NAMES[trial["model"]], trial["trial"]
            if key in changes:
                file = trials / trial["model"] / (trial["trial"] + ".json.gz")
                jobs.append(
                    pool.submit(check, file, args.out, args.typescript, changes[key])
                )
        save(args.out / "offers.tsv", [r for job in jobs for r in job.result()])
