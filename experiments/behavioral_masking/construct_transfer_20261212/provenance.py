"""Trace planner citations through actual writer prompts and frozen execution slots."""

import argparse
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from research.construct_review_20261212.audit import BASE, requests_audit, rows, table

STEP = re.compile(r"^\[step (\d+),", re.MULTILINE)
PAIR = re.compile(r"^\[P(\d+) \|", re.MULTILINE)


def codes(positions):
    return ",".join(map(str, sorted(positions)))


def trace(question, messages, valid_steps):
    steps = set(question["steps"])
    pairs = set(question["pair_ranks"])
    seen_steps = set(map(int, STEP.findall(messages)))
    seen_pairs = set(map(int, PAIR.findall(messages)))
    return {
        "cited_pairs": codes(pairs),
        "cited_steps": codes(steps),
        "missing_steps": codes(steps - valid_steps),
        "shown_pairs": codes(seen_pairs),
        "shown_steps": codes(seen_steps),
        "cited_pair_shown": int(bool(pairs & seen_pairs)),
        "cited_step_shown": int(bool(steps & seen_steps)),
        "runner_example": int("RELATED SETUP FROM A RUNNER" in messages),
    }


def counts(slots):
    fields = (
        "cited_pairs",
        "cited_steps",
        "missing_steps",
        "shown_pairs",
        "shown_steps",
        "cited_pair_shown",
        "cited_step_shown",
        "runner_example",
    )
    return {"n": len(slots), **{k: sum(bool(s[k]) for s in slots) for k in fields}}


def analyze(root, dest):
    calls, names, records = [], {}, []
    scores = {row["case"]: row for row in rows(root / "score/evidence.tsv")}
    plan = Path(read_json(root / "gen/plan.json")["ranked"])
    for sid, result in scores.items():
        raw = read_json(
            BASE
            / "20261109_combination_alternatives_n88_r01/cases"
            / sid
            / "evaluation_failures.json"
        )
        names[sid] = {
            re.sub(r"^\[(?:f2p|p2p)\]\s*", "", t["name"]).casefold()
            for t in raw["failed_tests"]
        }
        source = root / "plan/cases" / sid
        calls.extend((sid, p) for p in sorted(source.glob("*/request.json")))
        valid_steps = set(
            map(int, STEP.findall(read_json(source / "evidence.json")["checks"]))
        )
        for item in read_json(plan / "cases" / sid / "selection.json"):
            if "invalid" in item:
                continue
            rank = item["rank"]
            folder = (
                root
                / "gen/cases"
                / sid
                / "agentic_construct/exec"
                / f"slot_{rank:02d}/agent"
            )
            first = read_json(folder / "turn_01_request.json")
            prompt = "\n".join(
                m["content"] for m in first["messages"] if m["role"] == "user"
            )
            calls.extend((sid, p) for p in sorted(folder.glob("turn_*_request.json")))
            records.append(
                {
                    "case": sid,
                    "slot": rank,
                    "representative": int(
                        result["status"] == "hit" and str(rank) == result["slot_rank"]
                    ),
                    **trace(item, prompt, valid_steps),
                }
            )
    reps = [s for s in records if s["representative"]]
    cost = read_json(root / "score/budget.json")
    if cost["usage"]["requests"] != len(calls) or len(reps) != cost["hit_count"]:
        raise ValueError(f"{root}: missing prompts or representatives")
    dest.mkdir(parents=True)
    table(dest / "slots.tsv", records)
    return {
        "user_messages": requests_audit(calls, names),
        "generated": counts(records),
        "representatives": counts(reps),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    summary = {path.name: analyze(path, args.out / path.name) for path in args.runs}
    write_json(args.out / "summary.json", summary)
    print(summary)
