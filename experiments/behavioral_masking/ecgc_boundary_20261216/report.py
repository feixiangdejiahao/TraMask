"""Join blind artifacts with historical and new retrospective adjudication."""

import ast
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_enumeration_20261216.report import signature

R = Path("results/behavioral_masking")
P = R / "20261216_ecgc_reverse_panel_r12"
W = Path("research/ecgc_boundary_20261216")


def table(path):
    rows = read_rows(path)
    data = {v["key"]: v for v in rows}
    assert len(rows) == len(data)
    return data


def compare(trace, dest):
    dest.mkdir()
    cases = table(R / "20261216_ecgc_audit_report_r03/cases.tsv")
    targets = table(R / "20261215_ecgc_all_outcomes_r03/targets.tsv")
    older = table(R / "20261215_ecgc_all_report_r01/deliveries.tsv")
    trace_rows = table(trace / "trace.tsv")
    judgments = [
        v for model in ("ds", "glm", "luna") for v in read_rows(W / (model + ".tsv"))
    ]
    primary = {v["key"]: v for v in judgments}
    assert (
        cases.keys() == trace_rows.keys() == primary.keys()
        and len(judgments) == len(cases) == 110
    )
    check = table(W / "calibration.tsv")
    assert set(check) == {k for k, v in primary.items() if v["class"] == "F"}
    adjustments = table(W / "decision.tsv")
    assert {k for k, v in check.items() if v["tier"] == "C"} <= adjustments.keys()
    tails = table(W / "pool_review.tsv")
    assert set(tails) == {k for k, v in trace_rows.items() if int(v["pool"]) > 10}
    known = defaultdict(set)
    for v in read_rows(R / "20261216_ecgc_reverse_verified_r06/known.tsv"):
        if v["key"] in cases:
            known[v["key"]].add(int(v["after"]))
    legacy = defaultdict(Counter)
    for v in read_rows(R / "20261215_ecgc_all_links_r01/links.tsv"):
        legacy[v["key"]][v["origin"]] += 1
    stages = Counter((v["key"], v["stage"]) for v in read_rows(trace / "edits.tsv"))
    rows = []
    advances = []
    for k, c in cases.items():
        assert (
            c["patch_sha256"] == targets[k]["patch_sha256"] == older[k]["patch_sha256"]
        )
        assert c["failed"] == targets[k]["failed_test"]
        f = primary[k]
        m = trace_rows[k]
        size = int(m["pool"])
        if k in tails:
            assert all(stages[k, s] == int(tails[k][s]) for s in ("merged", "tail"))
        assert (
            stages[k, "top"] == int(m["top"])
            and size == stages[k, "tail"] + stages[k, "top"]
        )
        snapshot = read(trace / k / "ablation.json")
        program = read(P / k / "choices.json")
        labels = {u["label"] for u in read(P / k / "uses.json")}
        assert read(P / k / "uses.json") == read(
            R / "20261216_ecgc_joint_final_r01" / k / "uses.json"
        )
        anchors = set(f["anchors"].split(",")) - {"-"}
        assert anchors <= labels and legacy[k].total() == int(older[k]["valid"])
        visible = set(snapshot["visible"])
        pairs = {(a, b) for a, b, _ in snapshot["pairs"] if a and b}
        prior = pairs | {(b, a) for a, b in pairs}
        assigned = [v for v in program if v["rank"] in known[k]]
        rank = int(f["rank"])
        assert (rank in known[k]) == (f["class"] == "P") == bool(rank)
        assert known[k] <= set(snapshot["preserved"])
        earlier = read(R / "20261216_ecgc_contrast_panel_r09" / k / "choices.json")
        previous = set(map(signature, earlier))
        for v in program:
            if signature(v) not in previous:
                advances.append(
                    dict(
                        key=k,
                        task=c["task"],
                        rank=v["rank"],
                        change=v["variant"],
                        read=v["read"],
                    )
                )
        classification = check[k]["tier"] if k in check else f["class"]
        outcome = adjustments[k]["final"] if k in adjustments else classification
        assert outcome in {"A", "B", "R", "P", "L", "M", "U"}

        def count(seq):
            return sum(bool(x) for x in seq)

        rows.append(
            dict(
                key=k,
                task=c["task"],
                model=c["model"],
                group=c["group"],
                language=c["language"],
                category=c["category"],
                failed=c["failed"],
                final=outcome,
                initial=f["class"],
                review=classification,
                rank=rank,
                any_ranks=sorted(known[k]),
                hit=int(bool(assigned)),
                mechanism=f["mechanism"],
                anchors=f["anchors"],
                basis=f["basis"],
                review_reason=check[k]["reason"] if k in check else "",
                adjudication=adjustments[k]["note"] if k in adjustments else "",
                pool_group="empty" if size == 0 else "all" if size <= 10 else "cut",
                old_primary=int(c["old_primary"]),
                old_any=int(c["old_any"]),
                origin=older[k]["hit_origin"],
                old_semantic=legacy[k]["semantic"],
                old_mechanical=legacy[k]["program"],
                old_blocker=c["blocker"],
                hidden=",".join(sorted(anchors - visible)),
                all_cards=int(bool(anchors) and anchors <= visible),
                previous_audit_visible=int(
                    set(ast.literal_eval(c["labels"])) <= visible
                ),
                cited_pair=int(any({a, b} <= anchors for a, b in pairs)),
                paired=count((v["host"], v["donor"]) in prior for v in program),
                paired_known=count((v["host"], v["donor"]) in prior for v in assigned),
                transfers=count(v["generator"].startswith("changes/") for v in program),
                old_trace=c["trace"],
                patch_sha256=c["patch_sha256"],
                ctrf=targets[k]["ctrf"],
                **{n: int(z) for n, z in m.items() if n != "key"},
            )
        )
    save(dest / "deliveries.tsv", rows)
    save(dest / "new.tsv", advances)
    summary = []
    for dimension in ["overall", "pool_group", "model", "group", "final", "category"]:
        for x in sorted(
            {v[dimension] for v in rows} if dimension != "overall" else ["all"]
        ):
            subset = [v for v in rows if dimension == "overall" or v[dimension] == x]
            grouped = Counter(v["final"] for v in subset)
            nums = (
                "raw",
                "experiments",
                "pool",
                "top",
                "transfers",
                "prior",
                "aligned",
                "flows",
                "visible_pairs",
                "visible_flows",
                "question",
                "paths",
                "previous_audit_visible",
                "all_cards",
                "cited_pair",
                "paired",
                "paired_known",
                "hit",
                "old_primary",
                "old_any",
                "old_semantic",
                "old_mechanical",
                "changed_members",
                "changed_order",
                "pool_change",
            )
            summary.append(
                dict(
                    dimension=dimension,
                    value=x,
                    n=len(subset),
                    tasks=len({v["task"] for v in subset}),
                    **{
                        lab: grouped[lab] for lab in ["P", "A", "B", "L", "R", "M", "U"]
                    },
                    **{n: sum(v[n] for v in subset) for n in nums},
                    **{
                        n + "_cases": sum(v[n] > 0 for v in subset)
                        for n in (
                            "raw",
                            "prior",
                            "flows",
                            "visible_pairs",
                            "visible_flows",
                            "paths",
                            "old_semantic",
                        )
                    },
                    **{
                        n + "_cases": sum(v["pool_group"] == n for v in subset)
                        for n in ("empty", "all", "cut")
                    },
                )
            )
    save(dest / "counts.tsv", summary)
    write_json(
        dest / "origins.json",
        dict(
            legacy_blockers=Counter(v["old_blocker"] for v in rows),
            legacy_empty=Counter(v["old_blocker"] for v in rows if not v["raw"]),
            initial=Counter(v["initial"] for v in rows),
            independent=Counter(v["review"] for v in rows),
            current=Counter(v["final"] for v in rows),
            known_and_old=sum(v["hit"] and v["old_any"] for v in rows),
            old_only=[v["key"] for v in rows if v["old_any"] and not v["hit"]],
            current_only=[v["key"] for v in rows if v["hit"] and not v["old_any"]],
        ),
    )
    print(summary[0])


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:]))
