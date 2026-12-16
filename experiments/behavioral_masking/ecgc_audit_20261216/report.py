"""Evaluate frozen displays and selections after the delivery-only experiments."""

import ast
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)

ROOT = Path("results/behavioral_masking")
AUDIT = Path("research/ecgc_audit_20261216")


def keyed(path):
    rows = read_rows(path)
    index = {r["key"]: r for r in rows}
    assert len(index) == len(rows)
    return index


def group(rows, field):
    groups = defaultdict(list)
    for r in rows:
        groups[r[field]].append(r)
    return groups


def run(trace, visible, panels, out):
    out.mkdir()
    members = keyed(visible / "members.tsv")
    wins = keyed(visible / "witnesses.tsv")
    current = keyed(ROOT / "20261216_ecgc_joint_external_r03/cases.tsv")
    targets = keyed(ROOT / "20261215_ecgc_all_outcomes_r03/targets.tsv")
    prev = keyed(ROOT / "20261215_ecgc_all_report_r01/deliveries.tsv")
    logs = keyed(ROOT / "20261216_ecgc_diagnosis_llm_r01/submissions.tsv")
    assert len(current) == 110 and current.keys() == logs.keys()
    data = {}
    for name, model in [
        ("ds", "deepseek-v4.1-flash-1017"),
        ("glm", "glm-5-3-flash"),
        ("luna", "gpt-6-luna"),
    ]:
        for k, audit in keyed(AUDIT / (name + ".tsv")).items():
            t = targets[k]
            m = members[k]
            c = current[k]
            l = logs[k]
            assert k not in data and all(audit.values())
            assert model == t["model"] == l["model"] == m["model"]
            assert l["patch_sha256"] == t["patch_sha256"] == prev[k]["patch_sha256"]
            assert c["representative"] == t["failed_test"]
            assert int(audit["gap"] == "hit") == int(c["primary"])
            path = ROOT / "20261216_ecgc_joint_final_r01" / k
            labels = set(re.findall(r"[UXD]\d+", audit["evidence"]))
            assert labels <= {r["label"] for r in read(path / "uses.json")}
            display = read(panels / k / "panels.json")
            sizes = display["sizes"]
            questions = display["displays"]
            state = (
                "empty"
                if not int(m["unique"])
                else ("excess" if int(m["unique"]) > 10 else "fits")
            )
            assert int(m["selected"]) == min(int(m["unique"]), 10)
            data[k] = dict(
                key=k,
                model=model,
                task=t["task"],
                failed=t["failed_test"],
                category=t["category"],
                **{a: b for a, b in audit.items() if a != "key"},
                **{a: b for a, b in m.items() if a not in ("key", "model", "task")},
                state=state,
                labels=sorted(labels),
                no_card=sorted(labels - sizes.keys()),
                visible=sorted(labels & questions["46000"].keys()),
                fit=int(
                    labels <= sizes.keys() and sum(sizes[j] for j in labels) <= 46000
                ),
                **{
                    "all_" + name: int(labels <= cards.keys())
                    for name, cards in questions.items()
                },
                current_verified=c["verified"],
                current_named=c["named"],
                past_reason=prev[k]["reason"],
                old_rank=prev[k]["rank"],
                old_path=prev[k]["ranking"],
                patch_sha256=t["patch_sha256"],
                actions=l["actions"],
                saved_reasoning=l["saved_reasoning_steps"],
                trajectory=l["trajectory"],
                ctrf=t["ctrf"],
                current_path=str(path),
            )
    assert data.keys() == current.keys()
    dataset = list(data.values())
    save(out / "cases.tsv", dataset)
    grouped = []
    for field in [
        "model",
        "language",
        "group",
        "category",
        "state",
        "protocol",
        "grade",
        "gap",
        "split",
    ]:
        for value, rows in group(dataset, field).items():
            counts = Counter(r["gap"] for r in rows)
            grouped.append(
                dict(
                    by=field,
                    value=value,
                    n=len(rows),
                    tasks=len({r["task"] for r in rows}),
                    **{
                        k: counts[k]
                        for k in [
                            "hit",
                            "joint",
                            "flow",
                            "source",
                            "contract",
                            "repeat",
                            "uncertain",
                        ]
                    },
                    empty=sum(r["state"] == "empty" for r in rows),
                    excess=sum(r["state"] == "excess" for r in rows),
                    **{
                        k: sum(int(r[k]) for r in rows)
                        for k in [
                            "selected",
                            "old_any",
                            "old_primary",
                            "intermediate",
                            "current_any",
                            "current_primary",
                            "actions",
                            "saved_reasoning",
                        ]
                    },
                )
            )
    save(out / "groups.tsv", grouped)
    pair_history = []
    for k, w in wins.items():
        a, b = (set(ast.literal_eval(w[l])) for l in ("host", "donor"))
        prior = read(trace / k / "projections.json")
        a &= set(prior["allowed"])
        pairs = set(map(tuple, prior["pairs"]))
        points = {label for pair in pairs for label in pair}
        display = read(panels / k / "panels.json")
        sizes = display["sizes"]
        costs = [
            sum(sizes[j] for j in {i, h})
            for i in a & sizes.keys()
            for h in b & sizes.keys()
        ]
        pair_history.append(
            dict(
                key=k,
                split=w["split"],
                protocol=w["protocol"],
                old_host=w["host"],
                old_donor=w["donor"],
                retained=w["allowed"],
                min_chars=min(costs) if costs else "",
                endpoints_in_prior=int(bool(a & points)) + int(bool(b & points)),
                pair=int(any(i in a and h in b for i, h in pairs)),
                reverse=int(any(h in a and i in b for i, h in pairs)),
                retained_today=w["current_any"],
                **{
                    "seen_" + t: int(bool(a & v.keys() and b & v.keys()))
                    for t, v in display["displays"].items()
                },
            )
        )
    save(out / "old_pairs.tsv", pair_history)
    groups = []
    for name, pool in [
        ("general", {k for k, r in data.items() if r["protocol"] == "general"}),
        (
            "joint_flow",
            {
                k
                for k, r in data.items()
                if r["protocol"] == "general" and r["gap"] in ("joint", "flow")
            },
        ),
        (
            "missing",
            {
                k
                for k, r in data.items()
                if r["protocol"] == "none" and int(r["selected"]) < 10
            },
        ),
        (
            "dev_general",
            {
                k
                for k, r in members.items()
                if r["protocol"] == "general" and r["split"] == "dev"
            },
        ),
    ]:
        for trt, section in group(
            read_rows(panels / "panels.tsv"), "treatment"
        ).items():
            rows = [r for r in section if r["key"] in pool]
            refs = [r for r in pair_history if r["key"] in pool]
            assert len(rows) == len(pool)
            groups.append(
                dict(
                    cohort=name,
                    treatment=trt,
                    n=len(pool),
                    hosts=sum(int(r["hosts"]) > 0 for r in rows),
                    **{
                        k: sum(int(r[k]) for r in rows)
                        for k in ["pairs", "flows", "docs", "chars"]
                    },
                    **{
                        k + "_cases": sum(int(r[k]) > 0 for r in rows)
                        for k in ["pairs", "flows", "links"]
                    },
                    historical=len(refs),
                    visible_historical=sum(r["seen_" + trt] for r in refs),
                    cited_all=sum(data[k]["all_" + trt] for k in pool if k in data)
                    if name != "dev_general"
                    else "",
                    cited_fit=sum(data[k]["fit"] for k in pool if k in data)
                    if name != "dev_general"
                    else "",
                )
            )
    save(out / "exposure.tsv", groups)
    simulated = []
    for r in dataset:
        choice = "old" if r["state"] == "empty" else "current"
        simulated.append(
            {
                "key": r["key"],
                "choice": choice,
                "any": r[choice + "_any"],
                "primary": r[choice + "_primary"],
                "gap": r["gap"],
            }
        )
    save(out / "archive.tsv", simulated)
    dev = []
    for row in read_rows(ROOT / "20261215_ew_ablation_r02/ablation.tsv"):
        k = row["sid"]
        if k in members:
            assert (row["complete"] == "True") == bool(int(members[k]["old_any"]))
            dev.append(
                {
                    **row,
                    "today": members[k]["current_any"],
                    "protocol": members[k]["protocol"],
                }
            )
    assert len(dev) == 36
    save(out / "dev.tsv", dev)
    tails = keyed(AUDIT / "tails.tsv")
    assert tails.keys() == {r["key"] for r in dataset if r["state"] == "excess"}
    for k, t in tails.items():
        assert int(t["tail"]) == int(data[k]["unique"]) - int(data[k]["selected"])
    positions = [
        p
        for p in read_rows(trace / "positions.tsv")
        if p["key"] in data and int(p["rank"])
    ]
    families = group(positions, "key")
    assert len(positions) == sum(int(r["selected"]) for r in dataset)
    repeated = [rows for rows in group(dataset, "task").values() if len(rows) > 1]
    write(
        out / "summary.json",
        dict(
            repos=len(group(dataset, "repository")),
            tasks=len(group(dataset, "task")),
            multi=len(repeated),
            same_failure=sum(len(group(g, "failed")) == 1 for g in repeated),
            same_gap=sum(len(group(g, "gap")) == 1 for g in repeated),
            only_changes=sum(
                all(p["family"].startswith("changes/") for p in rows)
                for rows in families.values()
            ),
            tail=sum(int(t["tail"]) for t in tails.values()),
            different_values_collapsed=sum(
                len(s) - 1
                for k in data
                for s in read(trace / k / "projections.json")["merged_distinct_values"]
            ),
            program_pairs_dev=dict(
                Counter((r["pure"] + "->" + r["today"]) for r in dev)
            ),
            lost_dev=dict(
                Counter(
                    r["origin"]
                    for r in dev
                    if r["complete"] == "True" and not int(r["today"])
                )
            ),
            **{
                k + "_tasks": len({r["task"] for r in dataset if int(r[k])})
                for k in ["old_any", "current_any", "current_primary"]
            },
            old_and_current=sum(
                int(r["old_any"]) * int(r["current_any"]) for r in dataset
            ),
            old_and_current_primary=sum(
                int(r["old_primary"]) * int(r["current_primary"]) for r in dataset
            ),
            mixed={
                k: sum(int(row[k]) for row in simulated) for k in ("any", "primary")
            },
            **{
                k: dict(Counter(r[k] for r in dataset))
                for k in ("gap", "state", "protocol")
            },
        ),
    )


if __name__ == "__main__":
    run(*map(Path, sys.argv[1:]))
