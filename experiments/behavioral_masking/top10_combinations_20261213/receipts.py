"""Inventory the two frozen upstream versions without repairing the historical prompt."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    LATER,
    TOP,
    archive,
    sources,
)
from experiments.behavioral_masking.upstream_alignment_20261213.compare import TRACE


def inventory(out):
    native, later, frames = [], [], []
    for src in sorted(TRACE.iterdir()):
        sid = src.name
        old = TOP / sid / "portfolio/cases" / sid
        original = archive(old / "packages.json.gz")
        recent = LATER / sid
        packages = archive(recent / "packages.json.gz")
        relations = archive(recent / "match_relations.json.gz")
        endpoints = {}
        for row in read_json(recent / "choices.json"):
            a, b = row["A"], row["B"]
            key = row["complete_identity"]
            endpoints[a, b] = row
            (rel,) = [
                m["relation"]
                for m in relations[key]
                if m["origin"] == row["origin"]
                and (m["relation"]["A"], m["relation"]["B"]) == (a, b)
            ]
            general = row["origin"] == "same_operation_and_source_connections"
            kinds = (
                sorted({q["atom"][0] for q in rel["source_relations"]})
                if general
                else []
            )
            later.append(
                {
                    "case": sid,
                    "rank": row["rank"],
                    "identity": key,
                    "origin": row["origin"],
                    "source_relations": " ".join(kinds),
                    "frames": len(rel["source_frames"]) if general else 0,
                }
            )
        for rank, doc, c, support, matches in sources(
            sid, read_json(src / "evidence.json")["pairs"]
        ):
            peer = endpoints.get((c["A"], c["B"]))
            delta = set()
            key = c["complete_identity"]
            if not peer:
                link = "different_pair"
            elif peer["complete_identity"] == key:
                link = "exact"
            else:
                for first, second in zip(
                    original[key], packages[peer["complete_identity"]], strict=True
                ):
                    delta.update(
                        k
                        for k in first.keys() | second.keys()
                        if k not in first or k not in second or first[k] != second[k]
                    )
                link = (
                    "carrier_ids"
                    if delta <= {"agent_carrier_ids", "carrier_ids"}
                    else "metadata"
                    if not delta.intersection(
                        {"text", "path", "ranges", "parts", "source"}
                    )
                    else "material"
                )
            ops = {c[k]: set() for k in "AB"}
            for s in support:
                for p in s["source_profiles"]:
                    ops[p["program"]].update(r["api"] for r in p["rows"])
            contexts = {
                q["atom"][1]
                for s in support
                for q in s["new_relations"]
                if q["atom"][0] == "context_pair"
            }
            both = ops[c["A"]] & ops[c["B"]] & contexts
            extra = sorted(
                {q["atom"][0] for s in support for q in s["external_relations"]}
            )
            offers = [f["proposal"] for s in support for f in s["frame_offers"]]
            for i, proposal in enumerate(offers, 1):
                if (
                    proposal["host_program"] != c["A"]
                    or proposal["donor_program"] != c["B"]
                ):
                    raise ValueError((sid, rank))
                edit = proposal["edit"]
                frames.append(
                    {
                        "case": sid,
                        "rank": rank,
                        "number": i,
                        "host": proposal["host_operation"]["api"],
                        "parent": edit["donor_parent"]["range"],
                        "hole": edit["hole"]["range"],
                        "replacement": edit["replacement"]["range"],
                        "slot": edit["child_slot"],
                        "read_ranges": [
                            x["range"] for x in proposal["preserved_observer_receipts"]
                        ],
                    }
                )
            native.append(
                {
                    "case": sid,
                    "rank": rank,
                    "origin": c["origin"],
                    "identity": key,
                    "views": len(support),
                    "contexts": len(contexts),
                    "both_profiles": len(both),
                    "external": " ".join(extra),
                    "frames": len(offers),
                    "later_rank": peer["rank"] if peer else "",
                    "alignment": link,
                    "changes": " ".join(sorted(delta)),
                    "aligned_matches": len(matches),
                }
            )
    table(out / "native.tsv", native)
    table(out / "later.tsv", later)
    table(out / "frames.tsv", frames)
    summary = {}
    for name, rows in [("native", native), ("later", later)]:
        summary[name] = {
            "origins": dict(Counter(r["origin"] for r in rows)),
            "frames": sum(r["frames"] for r in rows),
            "has_frames": sum(bool(r["frames"]) for r in rows),
        }
    summary["alignment"] = dict(Counter(r["alignment"] for r in native))
    summary["native"]["common"] = sum(bool(r["both_profiles"]) for r in native)
    summary["native"]["external"] = dict(
        Counter(r["external"] for r in native if r["external"])
    )
    summary["later"]["external"] = dict(
        Counter(r["source_relations"] for r in later if r["source_relations"])
    )
    write_json(out / "receipts.json", summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    inventory(p.parse_args().out)
