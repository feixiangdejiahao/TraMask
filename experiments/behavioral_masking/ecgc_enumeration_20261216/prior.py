"""Count relation records and whether their coordinates survive the fixed panel."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.role_alignment import syntax_key
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_enumeration_20261216.attribute import (
    PANEL,
    ROOT,
)
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def inspect(job):
    key, stats, trace = job
    args, _, observed = inputs(key, stats["external"])
    ws, programs, _, prior, _, _ = args
    index = Uses(*args[:5], observed, syntax_key=syntax_key)
    pool = read_json(PANEL / key / "program.json")
    assert read_json(PANEL / key / "uses.json") == read_json(
        ROOT / "20261216_ecgc_joint_final_r01" / key / "uses.json"
    )
    labels = {
        programs[j]["id"]: ws["uses"][i]["label"]
        for i, j in enumerate(ws["indices"] + ws["neighbors"])
    }
    raw = read_json(trace / f"{key}.json")["raw_pairs"]
    endpoints = set(index.relations)
    either = endpoints | {(d, h) for h, d in endpoints}
    counts = Counter(
        raw=sum(n for _, _, _, n in raw),
        raw_related_either=sum(n for _, h, d, n in raw if (h, d) in either),
        self_pairs=sum(h == d for h, d in endpoints),
        with_relation=int(bool(endpoints)),
        with_both_relation_and_pool=int(bool(endpoints and pool)),
        with_nonself_at_least_one_call=int(
            any(
                h != d and (index.by_label.get(h) or index.by_label.get(d))
                for h, d in endpoints
            )
        ),
        relations_in_index=sum(map(len, index.relations.values())),
        candidate_count=len(pool),
        possible_source_pairs=len(index.relations),
        orders=len(index.orders),
    )
    for row in pool:
        h, d = row["host"], row["donor"]
        p = row["path"]
        forward = index.relations.get((h, d), [])
        backward = index.relations.get((d, h), [])
        same = [v for v in forward if v[1] == p["at"]["api"]]
        counts.update(
            related_either=int(bool(forward or backward)),
            same_direction=int(bool(forward)),
            same_api=int(bool(same)),
            slot_match=int(bool(p["links"])),
        )

    atoms = Counter()
    for p in prior:
        a, b = labels.get(p["A"]), labels.get(p["B"])
        diffs = p["context_differences"]
        counts.update(
            prior=1,
            both=int(bool(a and b)),
            any_ports=int(any(d["ports"] for d in diffs)),
            differences=len(diffs),
            witnesses=len(p["context_witnesses"]),
            portless=sum(not d["ports"] for d in diffs),
            varying=sum(bool(d["varies"]) for d in diffs),
            different_no_port=sum(bool(d["varies"]) and not d["ports"] for d in diffs),
            relations=len(p["source_relations"]),
            frames=len(p["source_frames"]),
            returned=sum("returned_proposal_ref" in r for r in p["source_frames"]),
        )
        for r in p["source_relations"]:
            atoms[r["atom"][0], r["port"]] += 1
    return key, "external" if stats["external"] else "dev", counts, atoms


def main(trace, folder):
    folder.mkdir()
    with ProcessPoolExecutor(4) as workers:
        jobs = [(k, s, trace) for k, s in read_json(PANEL / "summary.json").items()]
        cases = list(workers.map(inspect, jobs))
    summary = {}
    for group in ("dev", "external"):
        totals = Counter()
        atoms = Counter()
        for _, split, c, a in cases:
            if split == group:
                totals.update(c)
                atoms.update(a)
        summary[group] = {
            "counts": totals,
            "atoms": [[k, p, n] for (k, p), n in atoms.most_common()],
        }
    fields = list(dict.fromkeys(k for _, _, count, _ in cases for k in count))
    save(
        folder / "cases.tsv",
        [{"key": k, "split": g, **{f: c[f] for f in fields}} for k, g, c, _ in cases],
    )
    write_json(folder / "summary.json", summary)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
