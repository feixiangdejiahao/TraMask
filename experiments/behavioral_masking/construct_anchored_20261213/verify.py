"""Link the actual writer slots and manually reviewed hits to the upstream sources."""

import argparse
from datetime import datetime
from pathlib import Path

from eviweave import anchored_transfer, observed_transfer
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_default_20261213.timing import requests
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_projection_20261212.score import (
    CASES,
    MODEL,
)
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import prompt, sent
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs


def reproject(root):
    """Reconstruct positions from the directed programs. Count explicit citations only."""
    plan = read_json(root / "plan/plan.json")
    assert plan["cases"] == CASES and "reused_from" not in plan
    tasks, _, _, _ = load_blind_case_inputs(CASES, need_submitted_patch=False)
    observed = plan["method"] in {"observed", "live"}
    for sid in CASES:
        src = root / "plan/cases" / sid
        data = read_json(src / "evidence.json")
        records = sources(sid, data["pairs"], align_carriers=True)
        projection = (
            observed_transfer.project(records, tasks[sid]["issue"])
            if observed
            else anchored_transfer.project(records)
        )
        for name, by_rank in projection.items():
            assert {str(k): v for k, v in by_rank.items()} == data[name], (sid, name)
        for view in ["trace", "decisions"] if observed else ["trace"]:
            body = read_json(src / view / "request.json")["messages"][1]["content"]
            for key in ["routes", "changes"] if observed else ["locations", "changes"]:
                for p, value in projection[key].items():
                    line = ", ".join(value) if key == "locations" else value
                    assert redact(f"P{p}: {line}") in body, (sid, view, p)
        sites = projection["routes" if observed else "locations"]
        reads = {p for p in sites if "call -> possible read:" in sites[p]}
        fixed = projection["changes"]
        selected = read_json(src / "selection.json")
        slots, linked, paired, intrinsic, with_read = [], [], [], [], []
        for q in selected:
            if "invalid" in q:
                continue
            k = q["rank"]
            slots.append(k)
            cited = set(q["pair_ranks"]) & sites.keys()
            if cited:
                linked.append(k)
                if q["steps"]:
                    paired.append(k)
            if cited & reads:
                with_read.append(k)
            text = prompt(root, sid, k)[1]["content"]
            if observed:
                for p in cited:
                    assert sent(f"P{p} {sites[p]}") in text, (sid, k, p)
            for p, edit in fixed.items():
                if any(
                    r["pair"] == p and r["use"] == "FIXED CHANGE: " + edit
                    for r in q["basis"]
                ):
                    assert sent(edit) in text
                    if edit in q["change"]:
                        intrinsic.append(k)
        if slots:
            assert len(intrinsic) >= len(fixed), sid
        yield {
            "case": sid,
            "pairs": len(data["pairs"]),
            "sites": len(sites),
            "possible_reads": len(reads),
            "fixed_changes": len(fixed),
            "writers": len(slots),
            "linked": linked,
            "linked_history": paired,
            "read": with_read,
            "fixed": intrinsic,
        }


def verify(root, out):
    evidence = {r["case"]: r for r in read_rows(root / "score/evidence.tsv")}
    assert sorted(evidence) == CASES
    calls = {k: requests(root / k).total() for k in ("plan", "gen")}
    if (root / "completion.json").exists():
        mean = None  # The interrupted scheduler never emitted its timing windows.
    else:
        timing = read_json(root / "timing/summary.json")
        assert calls == timing["requests"]
        mean = timing["mean_with_shared_s"]
    score = read_json(root / "score/budget.json")
    assert score["model"] == MODEL
    assert score["within_slots"] and score["max_attempts_per_case"] <= 10
    rows = list(reproject(root))
    paths = ("linked", "linked_history", "read", "fixed")
    for row in rows:
        r = evidence[row["case"]]
        row["judgment"] = r["judgment"]
        row["hit"] = int(r["slot_rank"]) if r["judgment"] == "direct" else 0
        row["contrast"] = int(bool(row["hit"]) and r["comparison"] == "contrast")
        for name in paths:
            ranks = row.pop(name)
            row[name + "_hit"] = int(row["hit"] in ranks)
            row[name + "_writers"] = len(set(ranks))
            row[name + "_slots"] = " ".join(map(str, ranks))
    stamps = {
        k: datetime.fromisoformat((root / f"{k}.txt").read_text().strip())
        for k in ("start", "freeze", "eval_end")
    }
    deadline = datetime.fromisoformat("2026-12-13T22:00:00+08:00")
    hits = sum(bool(r["hit"]) for r in rows)
    assert hits == score["direct_count"]
    metrics = (
        "pairs",
        "sites",
        "possible_reads",
        "fixed_changes",
        "writers",
        "contrast",
        *(k + suffix for k in paths for suffix in ("_hit", "_writers")),
    )
    totals = {k: sum(r[k] for r in rows) for k in metrics}
    assert totals["writers"] == read_json(root / "audit/summary.json")["requested"]
    summary = {
        "run": root.name,
        "model": MODEL,
        "default_effort": True,
        "submissions": len(rows),
        "direct": hits,
        **totals,
        "cases_with_sites": sum(bool(r["sites"]) for r in rows),
        "cases_with_read": sum(bool(r["possible_reads"]) for r in rows),
        "native_attempts": score["native_attempts"],
        "max_attempts_per_case": score["max_attempts_per_case"],
        "tokens": score["usage"]["total_tokens"],
        "requests": calls,
        "mean_with_shared_s": mean,
        **{k: v.isoformat() for k, v in stamps.items()},
        "meets_target": hits >= 30 and stamps["eval_end"] < deadline,
    }
    out.mkdir(parents=True)
    table(out / "transfer.tsv", rows)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    verify(args.run, args.out)
