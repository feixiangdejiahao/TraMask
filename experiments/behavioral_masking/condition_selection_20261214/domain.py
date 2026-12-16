"""Freeze the pre-selection search domain, without outcome labels."""

import argparse
import gzip
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from eviweave.artifacts import read_json
from eviweave.material_combinations import validation_domain
from eviweave.semantic_selection.evidence import EvidenceSearch, SemanticEvidence
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    NAMES,
    RUN,
    rows,
)
from experiments.behavioral_masking.observation_ranking_20261214.static import recover
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS

ROOT = RUN.with_name("20261214_condition_selection")
TRIALS = Path(f"{RUN}_trials_r01")


def cases():
    # The cohort file is used solely to select trial identities.
    ids = {
        (r["model"], r["trial"])
        for r in rows(Path(f"{RUN}_compare_r01/comparison.tsv"))
    }
    return sorted(
        (
            r
            for r in read_json(TRIALS / "trials.json")
            if (NAMES[r["model"]], r["trial"]) in ids
        ),
        key=lambda r: (
            -(Path(f"{RUN}_static_r02") / r["model"] / (r["trial"] + ".json.gz"))
            .stat()
            .st_size
        ),
    )


def read(path):
    with gzip.open(path) as stream:
        return json.load(stream)


def run(case, out):
    trial = case["trial"]
    d = read(TRIALS / case["model"] / (trial + ".json.gz"))
    issue = (TASKS / case["task"] / "instruction.md").read_text()
    patch = Path(case["patch"]).read_bytes().decode()
    agent, stock, sources, submitted, _ = recover(d)
    native = validation_domain(
        agent,
        stock,
        sources,
        submitted,
        [],
        issue,
        patch,
        out,
        EvidenceSearch(SemanticEvidence()),
    )
    sources.update(native["derived_sources"])
    data = {
        "case": case,
        "issue": issue,
        "patch": patch,
        "submitted": submitted,
        "sources": sources,
        "material": native["programs"],
        "analyses": [
            {"occurrences": a["occurrences"], "issues": a["issues"]}
            for a in native["program_profiles"]
        ],
        "qualified": native["condition_domain"]["qualified"],
        "eligible": native["condition_domain"]["eligible"],
        "candidates": native["candidates"],
    }
    with gzip.open(out / (trial + ".json.gz"), "xt", compresslevel=1) as stream:
        json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
    return (
        trial,
        len(data["material"]),
        len(data["qualified"]),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--workers", type=int, default=16)
    args = p.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [pool.submit(run, c, args.out) for c in cases()]
        for j in as_completed(jobs):
            print(*j.result(), flush=True)
