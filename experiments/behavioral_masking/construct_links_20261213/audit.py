"""Count how static relations and check IDs travel to the frozen default requests."""

import argparse
import csv
import math
import re
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    DEFAULT,
    TOP,
    sources,
)


def write_table(dest, rows):
    with dest.open("w") as f:
        tab = csv.DictWriter(f, fieldnames=list(rows[0]), delimiter="\t")
        tab.writeheader()
        tab.writerows(rows)


def pair_rows(sid):
    msg = read_json(DEFAULT / sid / "trace/request.json")["messages"][1]["content"]
    lines = dict(re.findall(r"^\[P(\d+) \| A=U\d+ B=U\d+\](.*)$", msg, re.MULTILINE))
    pairs = read_json(DEFAULT / sid / "evidence.json")["pairs"]
    for i, doc, pick, es, matched in sources(sid, pairs):
        ctx = [
            x["atom"][1]
            for e in es
            for x in e["new_relations"]
            if x["atom"][0] == "context_pair"
        ]
        yield {
            "case": sid,
            "rank": i,
            "identity": pick["complete_identity"],
            "origin": pick["origin"],
            "has_packet_id": int("pair_identity" in doc),
            "connections": len(doc["code_connections"]),
            "kinds": " ".join(
                sorted({edge["relation"] for edge in doc["code_connections"]})
            ),
            "plan_kind": doc["plan"]["kind"],
            "same_as_plan": int(doc["plan"]["evidence"] == doc["code_connections"]),
            "patch_effects": len(
                (doc["shared_observation_context"] or {}).get(
                    "patch_callable_effects", []
                )
            ),
            "displayed": int(bool(lines[str(i)].strip())),
            "later_match": int(bool(matched)),
            "views": len(es),
            "max_new": max((e["new_relation_count"] for e in es), default=0),
            "context_ops": len(set(ctx)),
            "external": int(any(e["external_relations"] for e in es)),
            "frame": int(any(e["frame_offers"] for e in es)),
        }


def references():
    marks = Counter()
    totals = Counter()
    with (DEFAULT.parents[1] / "score/evidence.tsv").open() as f:
        hits = {
            (r["case"], int(r["rank"]))
            for r in csv.DictReader(f, delimiter="\t")
            if r["judgment"] == "direct"
        }
    for sid in CASES:
        folder = DEFAULT / sid
        blocks = Counter(
            map(
                int,
                re.findall(
                    r"^\[step (\d+),",
                    read_json(folder / "evidence.json")["checks"],
                    re.MULTILINE,
                ),
            )
        )
        totals.update(
            blocks=blocks.total(),
            step_ids=len(blocks),
            ambiguous_ids=sum(k > 1 for k in blocks.values()),
        )
        selected = read_json(folder / "selection.json")
        if not (folder / "suggestions.json").exists():
            assert all("invalid" in r for r in selected)
            continue
        length = [
            len(read_json(folder / tag / "parsed.json")[key])
            for tag, key in (
                ("trace", "uses"),
                ("factors", "selected"),
                ("decisions", "gates"),
            )
        ]
        groups = "".join(letter * n for letter, n in zip("TFD", length, strict=True))
        for row in selected:
            if "invalid" in row:
                continue
            totals.update(
                references=len(row["steps"]),
                ambiguous_refs=sum(blocks[x] > 1 for x in row["steps"]),
            )
            cited = {groups[i - 1] for i in row["row_ids"]}
            key = "".join(k for k in "TFD" if k in cited)
            marks[key] += 1
            if (sid, row["rank"]) in hits:
                totals["direct_" + key] += 1
    return {"selected_sources": marks, "selected_checks_and_hits": totals}


def common_lines():
    """Exact line reuse per task, not semantic equivalence or token savings."""

    def lines(text):
        metadata = (
            "--- ",
            "+++ ",
            "@@ ",
            "diff --git ",
            "[step ",
            "[P",
            "index ",
            "[...",
        )
        return {
            s
            for row in text.splitlines()
            if not row.startswith(metadata) and len(s := row.lstrip("+-").strip()) >= 16
        }

    totals = Counter()
    for sid in CASES:
        folder = DEFAULT / sid
        trace = read_json(folder / "trace/request.json")["messages"][1]["content"]
        change = read_json(folder / "decisions/request.json")["messages"][1]["content"]
        blocks, uses = trace.split("CHECKS FROM THE AUTHOR\n", 1)[1].split(
            "\n\nPAIRED USES\n", 1
        )
        patch = change.split("SUBMITTED PRODUCTION CHANGE\n", 1)[1]
        h = lines(blocks)
        p = lines(uses.rsplit("\n\nREQUEST\n", 1)[0])
        d = lines(patch.rsplit("\n\nREQUEST\n", 1)[0])
        totals.update(
            pair_lines=len(p),
            check_lines=len(h),
            diff_lines=len(d),
            p_and_h=len(p & h),
            p_and_d=len(p & d),
            d_and_h=len(d & h),
            p_and_any=len(p & (h | d)),
        )
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    rows = [r for sid in CASES for r in pair_rows(sid)]
    write_table(out / "pairs.tsv", rows)
    views = [r for r in rows if r["views"]]
    numbers = {}
    for key, items in (
        ("new_relations", views),
        ("distinct_context_operations", [r for r in views if r["context_ops"]]),
    ):
        vals = sorted(
            r["context_ops" if key.startswith("distinct") else "max_new"] for r in items
        )
        numbers[key] = {
            "n": len(vals),
            "median": median(vals),
            "p90": vals[math.ceil(0.9 * len(vals)) - 1],
            "maximum": max(vals),
        }
    stats = dict(
        top_k=sum(
            len(read_json(TOP / s / "portfolio/cases" / s / "choices.json"))
            for s in CASES
        ),
        default_pairs=len(rows),
        packet_identity=sum(r["has_packet_id"] for r in rows),
        matched_later=sum(r["later_match"] for r in rows),
        origins=Counter(r["origin"] for r in rows),
        plans=Counter(r["plan_kind"] for r in rows),
        plan_equals_edges=sum(r["same_as_plan"] for r in rows),
        relations=Counter(kind for r in rows for kind in r["kinds"].split()),
        connected=sum(bool(r["connections"]) for r in rows),
        connected_cases=len({r["case"] for r in rows if r["connections"]}),
        summaries=sum(bool(r["patch_effects"]) for r in rows),
        displayed=sum(r["displayed"] for r in rows),
        views=len(views),
        context=sum(bool(r["context_ops"]) for r in views),
        external=sum(r["external"] for r in views),
        both=sum(r["external"] for r in views if r["context_ops"]),
        frame=sum(r["frame"] for r in views),
        common_lines=common_lines(),
        **numbers,
        **references(),
    )
    write_json(out / "summary.json", stats)


if __name__ == "__main__":
    main()
