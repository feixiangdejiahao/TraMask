"""Follow the exact Grounded fixed pairs through the old and current selection paths."""

import argparse
import gzip
import inspect
import pickle
import sys
from pathlib import Path
from sys import monitoring

from eviweave.anchored_transfer import fixed_change
from eviweave.artifacts import read_json, write_json
from eviweave.condition_selection import _validations, choose
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    RESULTS_BM,
    TOP,
    archive,
    sources,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import (
    rows,
    save,
)

POOL = RESULTS_BM / "20261215_combination_pool_pool_r01"
REPLAY = RESULTS_BM / "20261214_observation_ranking_semantic_r03"
LATEST = RESULTS_BM / "20261214_construct_binding_materials_r01"


def ground(n):
    return RESULTS_BM / f"20261214_construct_grounded_r{n:02}"


def snapshot(path):
    with gzip.open(path) as stream:
        return pickle.load(stream)


def competition(pool, key):
    """Observe tie-broken ranks from the actual greedy loop before projection or closure."""
    lines, start = inspect.getsourcelines(_validations)
    item = start + next(
        i for i, s in enumerate(lines) if "if best is None or item > best:" in s
    )
    end = start + next(
        i for i, s in enumerate(lines) if s.strip() == "if best is None:"
    )
    records, ranks = [], []
    indices = {p["id"]: i for i, p in enumerate(pool["material"])}
    target = tuple(-indices[k] for k in key)

    def watch(code, line):
        if line == item:
            records.append(sys._getframe(1).f_locals["item"])
        elif line == end:
            old = next((x for x in records if x[2:] == target), None)
            if old is not None:
                ranks.append(1 + sum(x > old for x in records))
            else:
                ranks.append(None)
            assert max(records) == sys._getframe(1).f_locals["best"]
            records.clear()
        else:
            return monitoring.DISABLE

    profiles = [
        {
            "occurrences": [
                {
                    "api": c["api"],
                    "observations": c["possible_reads"],
                    "input_expressions": c["inputs"],
                }
                for c in p["sites"]
            ]
        }
        for p in pool["sites"]
    ]
    monitoring.use_tool_id(3, "legacy-ranks")
    monitoring.register_callback(3, monitoring.events.LINE, watch)
    monitoring.set_local_events(3, _validations.__code__, monitoring.events.LINE)
    try:
        result = choose(
            pool["material"], profiles, pool["links"], pool["prior"], pool["issue"]
        )
    finally:
        monitoring.set_local_events(3, _validations.__code__, 0)
        monitoring.register_callback(3, monitoring.events.LINE, None)
        monitoring.free_tool_id(3)
    assert result == pool["initial"]
    return ranks


def view_record(path, key):
    view = snapshot(path)
    ids = view["ids"]
    indices = [
        n for n, t in enumerate(view["pairs"]) if (ids[t["a"]], ids[t["b"]]) == key
    ]
    found = [n for n, t in enumerate(view["candidates"]) if t["pair_index"] in indices]
    frames = []
    for n in found:
        for ci in view["candidate_cells"][n]:
            receipt = view["atom_receipts"][ci]
            atom = receipt["atom"]
            if atom[0] == "context_pair":
                frames.append(
                    {
                        "cell": ci,
                        "target": receipt["target"],
                        "api": atom[1],
                        "contexts": [
                            {
                                slot: [view["values"][v] for v in values]
                                for slot, values in context
                            }
                            for context in atom[3]
                        ],
                    }
                )
    return {
        "pair_indices": indices,
        "candidate_indices": found,
        "context_pairs": frames,
        "external": [r for i in indices for r in view["pair_relations"].get(i, ())],
        "frames": [r for i in indices for r in view["pair_frames"].get(i, ())],
    }


def check(sid, evidence, judgments):
    (n,) = evidence["changes"]
    change = evidence["changes"][n]
    rank, doc, pick, supports, matches = next(
        r
        for r in sources(sid, evidence["pairs"], align_carriers=True)
        if r[0] == int(n)
    )
    origin = pick["origin"]
    key = pick["A"], pick["B"]
    identity = pick["complete_identity"]
    assert fixed_change(doc, matches) == change
    assert not supports and [m["origin"] for m in matches] == [origin]
    for path in (TOP / sid / "portfolio/cases" / sid, REPLAY / sid):
        assert (
            read_json(path / "rankings.json")[origin][0]["complete_identity"]
            == identity
        )
        assert (
            read_json(path / "choices.json")[rank - 1]["complete_identity"] == identity
        )
    assert (
        archive(REPLAY / sid / "match_relations.json.gz")[identity][0]["origin"]
        == origin
    )
    direct = fixed = 0
    invalid = {}
    for i in range(1, 17):
        arm = f"r{i:02}"
        first = read_json(ground(i) / "plan/cases" / sid / "selection.json")[0]
        if "invalid" in first:
            invalid[arm] = first["invalid"]
            assert not judgments[arm + "_slot_rank"]
            continue
        assert first["change"].startswith("FIXED CHANGE: " + change)
        hit = judgments[arm + "_judgment"] == "direct"
        fixed_hit = hit and judgments[arm + "_slot_rank"] == "1"
        if i in (1, 6):
            assert fixed_hit
        direct += hit
        fixed += fixed_hit

    path = POOL / sid
    metrics = read_json(path / "metrics.json")
    assert metrics["same_choices"]
    pool = snapshot(path / "pool.pkl.gz")
    ids = [p["id"] for p in pool["material"]]
    package = archive(TOP / sid / "portfolio/cases" / sid / "packages.json.gz")[
        identity
    ]
    for pid, original in zip(key, package, strict=True):
        if pid in ids:
            current = pool["material"][ids.index(pid)]
            for field in (original.keys() | current.keys()) - {
                "agent_eligible",
                "agent_carrier_ids",
                "carrier_ids",
            }:
                assert original[field] == current[field], (sid, pid, field)
    choices = read_json(LATEST / sid / "choices.json")
    assert [(ids[a], ids[b]) for a, b in pool["selected"]] == [
        (c["A"], c["B"]) for c in choices
    ]
    qualified = [p for p in pool["qualified"] if (ids[p["a"]], ids[p["b"]]) == key]
    views = [
        view_record(path / f"view{i}.pkl.gz", key) for i in range(len(metrics["views"]))
    ]
    ranks = competition(pool, key) if qualified else []

    def retained(k):
        return ",".join(
            f"P{c['rank']}.{side}" for c in choices for side in "AB" if c[side] == k
        )

    record = {
        "case": sid,
        "origin": origin,
        "legacy_rank": rank,
        "A": key[0],
        "B": key[1],
        "complete_identity": identity,
        "A_kind": doc["A"]["kind"],
        "B_kind": doc["B"]["kind"],
        "A_present": key[0] in ids,
        "B_present": key[1] in ids,
        "qualified": bool(qualified),
        "uniform": any(t["candidate_indices"] for t in views),
        "native": any((p["A"], p["B"]) == key for p in pool["prior"]),
        "first": ranks[0] if ranks else None,
        "best": min((n for n in ranks if n), default=None),
        "chosen": any((p["A"], p["B"]) == key for p in choices),
        "retained_A": retained(key[0]),
        "retained_B": retained(key[1]),
        "direct": direct,
        "fixed": fixed,
    }
    return record, {
        "change": change,
        "invalid": invalid,
        "qualified": qualified,
        "views": views,
        "greedy_ranks": ranks,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    scores = {r["case"]: r for r in rows(ground(17) / "comparison/cases.tsv")}
    records, facts = [], {}
    for p in sorted((ground(1) / "plan/cases").glob("*/evidence.json")):
        e = read_json(p)
        if e["changes"]:
            sid = p.parent.name
            record, facts[sid] = check(sid, e, scores[sid])
            records.append(record)
            print(sid, record["first"], record["best"], flush=True)
    args.out.mkdir(parents=True)
    save(args.out / "legacy.tsv", records)
    write_json(args.out / "facts.json", facts)
