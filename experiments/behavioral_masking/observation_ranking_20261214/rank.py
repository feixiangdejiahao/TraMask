"""Select candidates without assessment labels and freeze the chosen packages."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import read_json, write_json
from eviweave.material_rank_fusion import select_evidence_combinations
from eviweave.slice_behavior import write_behavior_graph
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    archive,
    sources,
)
from experiments.behavioral_masking.observation_ranking_20261214.replay import (
    CASES,
    TOP,
    VALIDATION_USE,
    nominated,
)
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM, upstream_pair_file

INPUTS = RESULTS_BM / "20261214_observation_ranking_inputs_r02"


def project(sid, d, candidates, out):
    offers, packages, matches = nominated(d["material"], d["attachments"], candidates)
    chosen = select_evidence_combinations(offers, d["transfers"])
    identities = {r["complete_identity"] for r in chosen}
    if d["transfers"]:
        original = archive(TOP / sid / "portfolio/cases" / sid / "packages.json.gz")
        specialist = {r["complete_identity"] for r in d["transfers"]} & identities
        docs = [
            {"rank": c["rank"], **{k: doc[k] for k in "AB"}}
            for c in d["choices"]
            if c["complete_identity"] in specialist
            for doc in [read_json(upstream_pair_file(sid, c["rank"]))]
        ]
        for _, _, pick, _, links in sources(sid, docs, align_carriers=True):
            key = pick["complete_identity"]
            packages[key] = original[key]
            matches.setdefault(key, []).extend(
                r for r in links if r["origin"] != VALIDATION_USE
            )
    selected = {k: packages[k] for k in sorted(identities)}
    relations = {k: matches[k] for k in sorted(identities)}
    write_json(out / "choices.json", chosen)
    write_behavior_graph(out / "packages.json.gz", selected)
    write_behavior_graph(out / "match_relations.json.gz", relations)
    return chosen


def replay(sid, out, baseline):
    d = archive(INPUTS / f"{sid}.json.gz")
    folder = out / sid
    if "scope" in d:
        write_json(folder / "scope.json", d["scope"])
        return sid, "restricted"
    start = perf_counter()
    if baseline:
        candidates = d["candidates"]
    else:
        from experiments.behavioral_masking.observation_ranking_20261214.frozen import select

        candidates = select(
            d["material"], d["analyses"], d["qualified"], d["candidates"]
        )
    elapsed = perf_counter() - start
    chosen = project(sid, d, candidates, folder)
    if baseline and chosen != d["choices"]:
        raise ValueError(f"{sid} historical and reconstructed rankings differ")
    old = {r["complete_identity"] for r in d["choices"]}
    write_json(folder / "timing.json", {"select_seconds": elapsed})
    return (
        sid,
        len(chosen),
        sum(c["complete_identity"] not in old for c in chosen),
        round(elapsed, 3),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--cases", nargs="+", default=CASES)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        jobs = [
            workers.submit(replay, sid, args.out, args.baseline) for sid in args.cases
        ]
        for done in as_completed(jobs):
            print(*done.result(), flush=True)
