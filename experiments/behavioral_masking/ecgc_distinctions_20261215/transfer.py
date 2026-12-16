"""Measure static selection on cached native programs, before interface and usage expansion."""

import argparse
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
from pathlib import Path

import tomllib

from eviweave.artifacts import read_json, write_json
from eviweave.condition_selection import choose
from eviweave.operation_contexts import operation_sites
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import panel
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS

ROOT = Path("results/behavioral_masking")
STATIC = ROOT / "20261214_observation_ranking_static_r02"
INDEX = ROOT / "20261214_observation_ranking_trials_r01/trials.json"
PANEL = ROOT / "20261215_ecgc_panel_r10/sources.json"
INVENTORY = ROOT / "20261120_oracle_cohort_n88_r01/inventory.json"
EXCLUDED = (
    "actionlint-",
    "bandit-",
    "httpx-deterministic-cookie-store",
    "ipython-session-",
    "onedump-",
    "pwntools-",
)


def repository(url):
    return url.lower().removesuffix(".git")


def materials(case):
    path = STATIC / case["model"] / (case["trial"] + ".json.gz")
    with gzip.open(path) as stream:
        data = json.load(stream)
    task = TASKS / case["task"]
    meta = tomllib.loads((task / "task.toml").read_text())["metadata"]
    issue = (task / "instruction.md").read_text()
    patch = Path(case["patch"]).read_bytes().decode()
    assert case == data["case"] and data["base"].startswith(meta["base_commit_hash"])
    assert sha256(patch.encode()).hexdigest() == data["patch_sha256"]
    assert sha256(issue.encode()).hexdigest() == data["issue_sha256"]

    programs, profiles = data["material"], data["analyses"]
    links = data["qualified"]
    pairs = (r for r in data["candidates"] if r["B"] is not None)
    prior = [
        {"A": r["A"], "B": r["B"], "source_relations": r["source_relations"], "rank": i}
        for i, r in enumerate(pairs, 1)
    ]
    selected = choose(programs, profiles, links, prior, issue)
    sites = [operation_sites(p) for p in profiles]
    workspace = panel(programs, sites, links, selected, issue, patch)
    return meta, data, programs, sites, prior, workspace, issue, selected


def project(case):
    meta, data, programs, sites, prior, workspace, issue, selected = materials(case)
    # No draft to revise. The selector ignores surrounding code in this mode.
    issues = []
    rows = select(
        workspace,
        programs,
        sites,
        prior,
        issue,
        (),
        observed={},
        issues=issues,
    )
    return {
        "model": case["model"],
        "trial": case["trial"],
        "task": case["task"],
        "repository": repository(meta["repository_url"]),
        "patch": data["patch_sha256"],
        "links": len(data["qualified"]),
        "prior": len(prior),
        "selected": len(selected),
        "hosts": len(workspace["indices"]),
        "neighbors": len(workspace["neighbors"]),
        "issues": issues,
        "contrasts": sum("invalid" not in row for row in rows),
        "rows": rows,
    }


def counts(rows):
    active = [r for r in rows if r["contrasts"]]
    return {
        "trials": len(rows),
        "tasks": len({r["task"] for r in rows}),
        "repositories": len({r["repository"] for r in rows}),
        "trials_with_hosts": sum(bool(r["hosts"]) for r in rows),
        "issues": sum(len(r["issues"]) for r in rows),
        "triggered_trials": len(active),
        "triggered_tasks": len({r["task"] for r in active}),
        "triggered_repositories": len({r["repository"] for r in active}),
        "contrasts": sum(r["contrasts"] for r in rows),
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--workers", type=int, default=6)
    args = p.parse_args()
    args.out.mkdir()
    cases = read_json(INDEX)
    excluded = [c for c in cases if c["task"].startswith(EXCLUDED)]
    write_json(args.out / "excluded.json", [c["trial"] for c in excluded])
    with ProcessPoolExecutor(args.workers) as workers:
        records = list(workers.map(project, [c for c in cases if c not in excluded]))

    # Join the comparison panel only after selection.
    ids = read_json(PANEL)
    old = [c for c in read_json(INVENTORY)["cases"] if c["case"] in ids]
    old_tasks = {c["task"] for c in old}
    old_repos = {repository(c["repository"]) for c in old}
    old_patches = {
        (c["task"], sha256(Path(c["submitted_patch"]).read_bytes()).hexdigest())
        for c in old
        if not c["task"].startswith(EXCLUDED)
    }
    for r in records:
        assert (r["task"], r["patch"]) not in old_patches
        r["group"] = (
            "same_task"
            if r["task"] in old_tasks
            else "same_repository_new_task"
            if r["repository"] in old_repos
            else "new_repository"
        )
    write_json(args.out / "trials.json", records)
    report = {
        "cache": str(STATIC),
        "panel": str(PANEL),
        "excluded": len(excluded),
        "all": counts(records),
    }
    for key in ("model", "group", "repository"):
        report[key] = {
            k: counts([r for r in records if r[key] == k])
            for k in sorted({r[key] for r in records})
        }
    write_json(args.out / "summary.json", report)
    print(report["all"])
