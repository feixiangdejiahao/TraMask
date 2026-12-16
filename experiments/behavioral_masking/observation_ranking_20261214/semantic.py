"""Replay the observation-ranking experiment on its historical semantic portfolio."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.historical_portfolio import select_combinations
from eviweave.material_combinations import (
    attach_contexts,
    validation_domain,
    write_combination_evidence,
)
from eviweave.material_io import read_material_programs
from eviweave.material_rank_fusion import select_evidence_combinations
from eviweave.semantic_selection.evidence import EvidenceSearch, SemanticEvidence
from experiments.behavioral_masking.observation_ranking_20261214.capture import (
    collect_inputs,
)
from experiments.behavioral_masking.observation_ranking_20261214.frozen import (
    load_grounded_evidence,
    select,
)
from experiments.behavioral_masking.observation_ranking_20261214.replay import (
    CASES,
    TOP,
    VALIDATION_USE,
    archive,
    nominated,
)
from research.v6_host_graft_20261206.case_inputs import upstream_pair_file


def historical_search(
    authored, repo, sources, hashes, executions, issue, patch, replay, ts
):
    """Capture the control before the frozen proposal step and fuse once."""
    semantic = EvidenceSearch(SemanticEvidence())
    snapshot = {}
    with collect_inputs(snapshot):
        native = validation_domain(
            authored, repo, sources, hashes, executions, issue, patch, replay, semantic
        )
    native["candidates"] = select(
        snapshot["material"],
        snapshot["analyses"],
        snapshot["qualified"],
        snapshot["candidates"],
    )
    native["nomination_programs"].update(
        row[side]
        for row in native["candidates"]
        for side in "AB"
        if row[side] is not None
    )
    result = select_combinations(
        authored,
        repo,
        sources,
        hashes,
        executions,
        issue,
        patch,
        native,
        typescript=ts,
        semantic=semantic,
    )
    result["sources"] = {**sources, **native["derived_sources"]}
    attach_contexts(result, native)
    return result, snapshot


def check(sid, out, ts):
    folder = out / sid
    task = read_json(upstream_pair_file(sid, 1))
    if "input_scope" in task:
        write_json(folder / "scope.json", task["input_scope"])
        return sid, "restricted"
    restored = TOP / sid / "restore/cases" / sid
    authored, repo = read_material_programs(restored)
    sources = archive(restored / "sources.json.gz")
    result, snapshot = historical_search(
        authored,
        repo,
        sources,
        read_json(restored / "submitted_sources.json"),
        archive(restored / "observed_executions.json.gz"),
        task["issue"],
        task["submitted_patch"],
        restored / "original_replay",
        ts,
    )
    return sid, *write_check(folder, result, snapshot, task["issue"])


def write_check(folder, result, snapshot, issue):
    write_combination_evidence(folder, result)
    stock, _, _ = nominated(
        snapshot["material"], snapshot["attachments"], snapshot["candidates"]
    )
    others = [
        r for k, rs in result["rankings"].items() if k != VALIDATION_USE for r in rs
    ]
    # Do not recompute a host's receiver boundaries when the inputs are
    # identical. For changed queues report only merges we can reconstruct.
    if stock == result["rankings"][VALIDATION_USE]:
        old = result["choices"]
    else:
        assert not result["rankings"].get("receiver_return")
        old = select_evidence_combinations(stock, others)
    write_json(folder / "control.json", old)
    evidence = load_grounded_evidence(folder, issue)
    changed = [
        p["rank"]
        for p in result["choices"]
        if p["complete_identity"] not in {r["complete_identity"] for r in old}
    ]
    hints = {
        n: r
        for n, r in evidence["relations"].items()
        if r.startswith("Static combination")
    }
    write_json(folder / "check.json", {"changed": changed, "hints": hints})
    return len(old), len(result["choices"]), changed, list(hints)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--typescript", type=Path)
    parser.add_argument("cases", nargs="*", default=CASES)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(12) as workers:
        jobs = [
            workers.submit(check, sid, args.out, args.typescript) for sid in args.cases
        ]
        for job in jobs:
            print(*job.result(), flush=True)
