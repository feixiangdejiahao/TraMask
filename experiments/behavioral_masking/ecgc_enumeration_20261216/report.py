"""Join frozen labels after replay. Unlabelled additions are not automatically negatives."""

import ast
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_enumeration_20261216.attribute import (
    PANEL,
    ROOT,
)

ARMS = ("_transfers", "changes", "prior")


def signature(c):
    return tuple(
        c.get(k)
        for k in ("host", "donor", "support", "keep", "control", "variant", "read")
    )


def yes(c):
    return int(bool(c))


def metrics(rows):
    return {
        "n": len(rows),
        **{
            field: sum(r[field] for r in rows)
            for field in (
                "raw",
                "unique",
                "selected",
                "selected_changes",
                "only_changes",
                "verified_cases",
                "verified_ranks",
                "direct",
                "join",
                "multi",
                "history",
                "linked",
                "flow",
                "proof",
                "window",
                "requirements",
                "observation",
                "source",
                "missing",
                "too_many",
                "locked_changes",
                "locked",
                "from_history",
                "both",
                "allowed",
                "raw_edge",
                "unique_edge",
                "selected_edge",
                "earlier_now_missing",
                "old_missing_with_pair",
                "old_missing_with_raw",
                "old_missing_with_unique",
                "old_missing_with_top",
            )
        },
        "empty": {
            k: sum(r[k] for r in rows if r["missing"])
            for k in (
                "direct",
                "join",
                "multi",
                "history",
                "source",
                "possible",
                "varied",
                "joint",
            )
        },
        "ablations": {
            name: {
                key: sum(r[name + "_" + key] for r in rows)
                for key in (
                    "cases",
                    "rows",
                    "retained",
                    "changed",
                    "gained",
                    "lost",
                    "retained_ranks",
                )
            }
            for name in ARMS
        },
        "verified_keys": [r["key"] for r in rows if r["verified_cases"]],
        "order_changed_by_prior": [r["key"] for r in rows if r["prior_changed"]],
        "missing_by_origin": dict(
            Counter(r["origin"] for r in rows if r["earlier_now_missing"])
        ),
        "old_hit_by_origin": dict(
            Counter(r["origin"] for r in rows if r["from_history"])
        ),
    }


def report(trace, out):
    out.mkdir()
    old = {
        r["key"]: r
        for r in read_rows(ROOT / "20261216_ecgc_audit_visible_r01/witnesses.tsv")
    }
    previous = {
        r["key"]: json.loads(r["exact_retained"])
        for r in read_rows(ROOT / "20261216_ecgc_routes_comparison_r02/cases.tsv")
    }
    # The Valibot path kept the same operands, pipeline and first read with
    # edited prose. This is a manual correspondence, not a generic rule.
    previous["7d23475a7d29609c"] = [1]
    # Add only the independently checked result from the frozen paired experiment.
    check = read_json(ROOT / "20261216_ecgc_routes_evidence_final_r01/summary.json")
    assert all(check["stable"].values()) and all(
        run["reached"] for run in check["runs"].values()
    )
    assert [
        check["runs"][side]["event"]["value"]["rows"][1]["value"]["is_closed"]
        for side in ("D", "R")
    ] == [False, True]
    previous["feb8b482405831fb"] = [1]
    totals = defaultdict(Counter)
    wins = defaultdict(set)
    positions = []
    cases = []
    deltas = []
    oldrows = []
    for key in read_json(trace / "keys.json"):
        t = read_json(trace / (key + ".json"))
        split = "external" if t["external"] else "dev"
        pool = read_json(PANEL / key / "program.json")
        ranked = read_json(PANEL / key / "choices.json")
        labels = set(previous[key])
        assert all(1 <= i <= len(ranked) for i in labels)
        refs = {signature(r) for r in ranked if r["rank"] in labels}
        original = [signature(r) for r in ranked]
        a, b = set(), set()
        if key in old:
            row = old[key]
            a, b = [set(ast.literal_eval(row[k])) for k in ("host", "donor")]

        def same(h, d, a=a, b=b):
            return (h in a and d in b) or (h in b and d in a)

        both = yes(a and b)
        can_run = yes(
            (a & set(t["host_labels"]) and b) or (b & set(t["host_labels"]) and a)
        )
        raw_edge = yes(any(same(h, d) for _, h, d, _ in t["raw_pairs"]))
        unique_edge = yes(any(same(r["host"], r["donor"]) for r in pool))
        top_edge = yes(any(same(r["host"], r["donor"]) for r in ranked))
        lost = key in old and not labels
        families = {}
        for family, n in t["raw"].items():
            if n:
                totals[split, family].update(raw=n, deliveries=1)
        for i, (r, tag) in enumerate(zip(pool, t["pool"], strict=True), 1):
            g, rank = tag["generator"], tag["top"]
            p = r["path"]
            if rank:
                families[rank] = g
            hits = int(rank in labels)
            if hits:
                wins[split, g].add(key)
            totals[split, g].update(
                unique=1,
                selected=yes(rank),
                verified=hits,
                locked=int(rank in t["protected"]),
            )
            positions.append(
                {
                    "key": key,
                    "split": split,
                    "position": i,
                    "family": g,
                    "rank": rank,
                    "known": hits,
                    "locked": int(rank in t["protected"]),
                    "host": r["host"],
                    "donor": r["donor"],
                    "operation": p["decision"]["operation"],
                    "slot": p["slot"],
                    "window": len(p["window"]),
                    "prior": yes(p["context_flows"]),
                    "link": yes(p["links"]),
                    "proof": yes(p["source_proof"]),
                    "alternative": len(r["alternatives"]),
                    "historical_pair": yes(same(r["host"], r["donor"])),
                }
            )
        changes = sum(g.startswith("changes/") for g in families.values())
        single = bool(changes and changes == len(ranked))
        origin = old[key]["previous_origin"] if key in old else ""
        call = t["calls"]
        edges = t["edges"]
        r = {
            "key": key,
            "split": split,
            "raw": sum(t["raw"].values()),
            "unique": len(pool),
            "selected": len(ranked),
            "selected_changes": changes,
            "only_changes": int(single),
            "verified_cases": yes(labels),
            "verified_ranks": len(labels),
            "direct": yes(call["direct"]),
            "possible": yes(call["possible"]),
            "varied": yes(call["varied"]),
            "joint": yes(call["joint"]),
            "join": yes(t["joins"]),
            "multi": yes(edges.get("multistep")),
            "history": yes(edges.get("history")),
            "observation": yes(t["observations"]),
            "source": yes(t["sources"]),
            "missing": int(not pool),
            "too_many": int(len(pool) > 10),
            "locked_changes": sum(
                families[i].startswith("changes/") for i in t["protected"]
            ),
            "locked": len(t["protected"]),
            "origin": origin,
            "from_history": yes(origin),
            "both": both,
            "allowed": can_run,
            "raw_edge": raw_edge,
            "unique_edge": unique_edge,
            "selected_edge": top_edge,
            "earlier_now_missing": int(lost),
            "old_missing_with_pair": lost and both,
            "old_missing_with_raw": lost and raw_edge,
            "old_missing_with_unique": lost and unique_edge,
            "old_missing_with_top": lost and top_edge,
        }
        for k, field in (
            ("linked", "links"),
            ("proof", "source_proof"),
            ("window", "window"),
            ("flow", "context_flows"),
            ("requirements", "requirements"),
        ):
            r[k] = sum(bool(c["path"][field]) for c in ranked)
        if key in old:
            oldrows.append(
                {
                    "key": key,
                    "task": old[key]["task"],
                    "origin": origin,
                    "now_verified": sorted(labels),
                    "both": both,
                    "can_host": can_run,
                    "old_pair_raw": raw_edge,
                    "old_pair_unique": unique_edge,
                    "old_pair_top": top_edge,
                    "raw": r["raw"],
                    "unique": len(pool),
                    "selected": len(ranked),
                    "selected_changes": changes,
                    "host": sorted(a),
                    "donor": sorted(b),
                    "old_change": old[key]["variant"],
                    "old_read": old[key]["read"],
                }
            )
        for name in ARMS:
            new = [signature(c) for c in t[name]]
            keep = refs.intersection(new)
            for k, v in {
                "cases": yes(new),
                "rows": len(new),
                "retained": yes(keep),
                "changed": int(new != original),
                "gained": len(set(new) - set(original)),
                "lost": len(set(original) - set(new)),
                "retained_ranks": len(keep),
            }.items():
                r[name + "_" + k] = v
            for c in t[name]:
                if signature(c) not in original:
                    deltas.append(dict(key=key, split=split, arm=name, **c))
        cases.append(r)
    save(out / "cases.tsv", cases)
    save(out / "positions.tsv", positions)
    save(out / "historic.tsv", oldrows)
    save(
        out / "families.tsv",
        [
            dict(split=s, gen=g, **v, wins=len(wins[s, g]))
            for (s, g), v in sorted(totals.items())
        ],
    )
    save(out / "new_slots.tsv", deltas)
    summary = {
        s: metrics([r for r in cases if r["split"] == s]) for s in ("dev", "external")
    }
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    report(*map(Path, sys.argv[1:]))
