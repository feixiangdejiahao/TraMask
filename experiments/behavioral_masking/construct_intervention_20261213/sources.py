"""Check the delivered interventions, use citations and common writer context."""

import argparse
import csv
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.experiment_input import writer_evidence
from eviweave.transfer import render_fragments
from eviweave.usage_projection import _excerpt
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

ARMS = ("real", "unpaired", "shuffled", "none_uniform", "merged", "full")


def common_request(path):
    req = read_json(path / "uses/request.json")
    user = req["messages"][1]
    before, _, after = user["content"].partition("\nSUGGESTED LINKS\n")
    links, request = after.split("\n\nREQUEST\n", 1)
    user["content"] = before + request
    shown = [
        tuple(map(int, v))
        for v in re.findall(r"^\[P(\d+) \| A=U(\d+) B=U(\d+)\]$", links, re.MULTILINE)
    ]
    return req, shown


def pair_texts(evidence, limit):
    def text(n):
        return _excerpt(evidence["fragments"][n - 1]["text"], limit)

    return [(text(r["A"]), text(r["B"])) for r in evidence["links"]]


def control(case, plans):
    by = {a: read_json(folder / "evidence.json") for a, folder in plans.items()}
    base = by["real"]
    request, links = common_request(plans["real"])
    for arm in ("shuffled", "unpaired", "real"):
        e = by[arm]
        req, shown = common_request(plans[arm])
        assert req == request
        assert shown == [(p["rank"], p["A"], p["B"]) for p in e["links"]]
        assert base["fragments"] == e["fragments"] and base["checks"] == e["checks"]
        if arm == "unpaired":
            assert not shown
        else:
            assert [q[:2] for q in links] == [q[:2] for q in shown]
            assert sorted(q[2] for q in links) == sorted(q[2] for q in shown)
    for arm in ("full", "merged"):
        assert (plans[arm] / "uses").samefile(plans["real"] / "uses")
        assert base == by[arm]
    assert (plans["full"] / "factors").samefile(plans["merged"] / "factors")
    assert not any(by["none_uniform"].values())
    row = {"case": case, "links": len(links)}
    for size in (2600, 1550):
        orig = set(pair_texts(base, size))
        row[f"intact_{size}"] = sum(p in orig for p in pair_texts(by["shuffled"], size))
    return row, by


def citation_report(folder, case, arm, true_links, ev):
    form = folder / "suggestions.json"
    rows = read_json(form)
    raw = read_json(folder / "uses/parsed.json")["uses"]
    paired_rows = list(zip(raw, rows, strict=True))
    proposed = [set(row["sources"]) for row in rows]

    def recovered(edges):
        return sum(any({p["A"], p["B"]} <= s for s in proposed) for p in edges)

    selection = folder / "selection.json"
    selected = (
        [q for q in read_json(selection) if "invalid" not in q]
        if selection.exists()
        else []
    )
    paired = [{l["A"], l["B"]} for l in true_links]
    return {
        "case": case,
        "arm": arm,
        "suggestions": len(rows),
        "invalid_source_rows": sum(
            before.get("sources") != after["sources"] for before, after in paired_rows
        ),
        "invalid_step_rows": sum(
            before.get("step") != after["step"] for before, after in paired_rows
        ),
        "with_sources": sum(bool(s) for s in proposed),
        "with_steps": sum(bool(r["step"]) for r in rows),
        "hypotheses": sum("origin" in r for r in rows),
        "shown_edges": recovered(ev["links"]),
        "true_edges": recovered(true_links),
        "selected": len(selected),
        "chosen_true": sum(
            any(both <= set(q["source_ids"]) for both in paired) for q in selected
        ),
        "chosen_steps": sum(bool(q["steps"]) for q in selected),
        "chosen_sources": sum(bool(q["source_ids"]) for q in selected),
    }


def writer_report(run, case, arm, ev, issue):
    root = run / "gen/cases" / case / "agentic_construct"
    evidence = writer_evidence(issue, ev)

    # Account for the writer's replacement of literal addresses.
    def clean(text):
        return redact(
            re.sub(
                r"[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z]{2,}\b",
                "[use a synthetic email address]",
                text,
            )
        )

    setup = clean(evidence["setup"])
    rows = []
    for q in read_json(root / "selection.json"):
        if "invalid" in q:
            continue
        slot = q["rank"]
        req = read_json(root / f"exec/slot_{slot:02d}/agent/turn_01_request.json")
        body = req["messages"][1]["content"]
        assert req["model"] == "ds/deepseek-flash"
        assert not re.search(r"^\[P\d+ \|", body, re.MULTILINE)
        visible = [int(uid) for uid in re.findall(r"^--- U(\d+) ", body, re.MULTILINE)]
        assert len(visible) == min(2, len(ev["fragments"]))
        if visible:
            expected = clean(
                render_fragments([ev["fragments"][i - 1] for i in visible], 1550)
            )
            if expected not in body:
                raise ValueError(f"fragment mismatch {arm}/{case}/{slot}")
        assert not setup or setup in body
        seen = set(map(int, re.findall(r"^\[step (\d+),", body, re.MULTILINE)))
        if arm == "none_uniform":
            assert not seen and not q["steps"] and not q["source_ids"]
        rows.append(
            {
                "case": case,
                "arm": arm,
                "slot": slot,
                "setup": int(bool(setup)),
                "cited_steps": len(q["steps"]),
                "omitted_steps": len(set(q["steps"]) - seen),
                "cited_sources": len(q["source_ids"]),
                "omitted_sources": len(set(q["source_ids"]) - set(visible)),
            }
        )
    return rows


def table(path, rows):
    with path.open("x") as f:
        out = csv.DictWriter(f, fieldnames=rows[0], delimiter="\t", lineterminator="\n")
        out.writeheader()
        out.writerows(rows)


def counts(rows):
    return {
        k: sum(r[k] for r in rows)
        for k, v in rows[0].items()
        if type(v) is int and k != "slot"
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--writers", action="store_true")
    args = parser.parse_args()
    controls = []
    suggestions = []
    slots = []
    for case in read_json(args.batch / "real/plan/plan.json")["cases"]:
        plans = {a: args.batch / a / "plan/cases" / case for a in ARMS}
        check, evidence = control(case, plans)
        controls.append(check)
        if args.writers:
            issue = read_json(plans["full"] / "factors/request.json")["messages"][1][
                "content"
            ].split("\n\nREQUEST\n", 1)[1]
        for a in ARMS:
            suggestions.append(
                citation_report(
                    plans[a], case, a, evidence["real"]["links"], evidence[a]
                )
            )
            if args.writers:
                slots.extend(writer_report(args.batch / a, case, a, evidence[a], issue))
    args.out.mkdir(parents=True)
    table(args.out / "controls.tsv", controls)
    table(args.out / "suggestions.tsv", suggestions)
    if slots:
        table(args.out / "slots.tsv", slots)
    summary = {"controls": counts(controls)}
    for a in ARMS:
        summary[a] = counts([r for r in suggestions if r["arm"] == a])
        if slots:
            summary[a].update(counts([r for r in slots if r["arm"] == a]))
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
