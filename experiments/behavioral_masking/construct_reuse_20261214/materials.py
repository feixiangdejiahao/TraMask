"""Generate or audit the local Top-10 from the fixed 37-case pilot's Step A manifests."""

import argparse
import subprocess
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.material_combinations import write_combinations
from eviweave.slice_behavior import read_behavior_graph
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.observation_ranking_20261214.replay import (
    CASES,
    TOP,
)
from research.v6_host_graft_20261206.case_inputs import (
    FRAGMENTS,
    load_delivered_only_context,
    upstream_pair_file,
)


def git_trees(checkpoint, base):
    """Compare the replayed trees from the task base, allowing different commit times."""
    log = subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--pull=never",
            "--entrypoint",
            "git",
            checkpoint["image_id"],
            "-C",
            "/app",
            "log",
            "--first-parent",
            "--format=%H %T %P",
            f"{base}..HEAD",
        ],
        text=True,
    )
    history = [line.split() for line in log.splitlines()]
    assert history[0][0] == checkpoint["head"] and history[-1][2] == base
    return [row[1] for row in history]


def run(sid, out, existing, delivered, base):
    task = read_json(upstream_pair_file(sid, 1))
    if "input_scope" in task:
        write_json(out / sid / "scope.json", task["input_scope"])
        return sid, None
    replay = TOP / sid / "restore/cases" / sid / "original_replay"
    path = replay / "tests/manifest.json"
    assert (replay / "inputs/model.patch").read_bytes().decode() == task[
        "submitted_patch"
    ]
    assert (replay / "inputs/instruction.md").read_text().strip() == task[
        "issue"
    ].strip()
    manifest = read_json(path)
    trees = git_trees(delivered, base)
    assert git_trees(manifest["checkpoint"], base) == trees, sid
    folder = (existing or out) / sid
    if existing is None:
        write_combinations(path, folder)
    choices = read_json(folder / "choices.json")
    matches = read_behavior_graph(folder / "match_relations.json.gz")
    assert len({p["B"] for p in choices}) == len(choices) <= 10
    assert len({frozenset((p["A"], p["B"])) for p in choices}) == len(choices)
    links = Counter(p["origin"] for p in choices)
    extra = [
        f"P{p['rank']} {m['relation']['usage_basis']}"
        for p in choices
        for m in matches[p["complete_identity"]]
        if "usage_basis" in m["relation"]
    ]
    audit = {
        "case": sid,
        "selection": str(folder),
        "manifest": str(path.resolve()),
        "tree": trees[0],
        "base": base,
        "submission_steps": len(trees),
        "selected": len(choices),
        "conditions": links["condition_coverage"],
        "uses": " | ".join(extra),
    }
    return sid, audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--audit",
        type=Path,
        help="Audit an existing selection without regenerating it.",
    )
    parser.add_argument("--workers", type=int, default=12)
    args = parser.parse_args()
    args.out.mkdir()
    slots = load_delivered_only_context(CASES)
    bases = {
        c["screen_id"]: c["base_commit"]
        for c in read_json(FRAGMENTS / "cases.json")["cases"]
    }
    audits = {}
    with ProcessPoolExecutor(args.workers) as pool:
        jobs = [
            pool.submit(
                run,
                sid,
                args.out,
                args.audit,
                slots[sid]["__delivered_slot__"]["checkpoint"],
                bases[sid],
            )
            for sid in CASES
        ]
        for job in as_completed(jobs):
            sid, audit = job.result()
            if audit is None:
                print(sid, "restricted", flush=True)
            else:
                audits[sid] = audit
                print(sid, audit["selected"], audit["uses"], flush=True)
    save(args.out / "audit.tsv", [audits[s] for s in sorted(audits)])
