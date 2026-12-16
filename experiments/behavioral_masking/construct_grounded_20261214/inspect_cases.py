"""Offline display only. Every slot is shown. Lexical overlaps are not judgments."""

import argparse
import re
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_budget_20261212.reviews import (
    portfolio_id,
)
from experiments.behavioral_masking.construct_budget_20261212.score import audit_slots
from experiments.behavioral_masking.construct_cross_20261213.inspect_case import (
    FAILURES,
    RESULTS_BM,
    ROOT,
    benchmark,
    clip,
    json_text,
    matching_rows,
)
from experiments.behavioral_masking.construct_projection_20261212.evaluate import (
    differences,
    strip_epoch_ms,
)

HISTORY = ("live", "cross_a", "cross_b", "cross_c")
NOTES = ROOT / "research/construct_gap_audit_20261213/cases"


def terms(text):
    split = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    return set(re.findall(r"[a-zA-Z][a-zA-Z0-9]{2,}", split.lower()))


def context(sid, show_history):
    """Show short versions of the original failures, outside the generation inputs."""
    failures = read_json(FAILURES / sid / "evaluation_failures.json")["failed_tests"]
    examples = [
        f"{i} {x['name'].split(' > ')[-1]} {clip(' '.join(x['message'].split()), 90)}"
        for i, x in enumerate(failures, 1)
    ]
    print(f"原失败 {len(failures)}", clip(" | ".join(examples), 380))
    causes = ROOT / "research/false_alarm_audit_20261212/causes.tsv"
    (prior,) = matching_rows(causes, sid)
    print("旧复核", prior["reason"])
    criteria = ROOT / "research/construct_projection_20261212/bench_criteria.tsv"
    names = [x["mechanism"] for x in matching_rows(criteria, sid)]
    if names:
        print("补充判据", " · ".join(names))
    previous = set()
    for arm in HISTORY:
        path = RESULTS_BM / f"20261213_construct_{arm}_r01/score/evidence.tsv"
        (row,) = matching_rows(path, sid)
        if row["judgment"] == "direct":
            if show_history:
                print(arm, row["mechanism"], row["evidence"], row["reference_note"])
            previous.update(
                terms(
                    " ".join(
                        row[k] for k in ("mechanism", "evidence", "reference_note")
                    )
                )
            )
    return previous


def compact(change, event):
    """Name D's row without changing the order or the compared values."""
    prefix = re.match(r'^\$\["value"\]\["rows"\]\[(\d+)\]', change)
    if not prefix:
        return change
    i = int(prefix[1])
    row = event["value"]["rows"][i]
    name = json_text(row["input"]) if isinstance(row, dict) and "input" in row else "?"
    field, _, values = change[prefix.end() :].partition(" ")
    field = re.sub(r'\["([a-zA-Z0-9_-]+)"\]', r".\1", field)
    return f"{i}:{name}{field} {values}"


def preview(d, other, previous, limit):
    changes = [compact(x, d) for x in differences(d, other)]
    if not changes:
        return "="
    if limit:
        changes.sort(key=lambda x: (-len(terms(x) & previous), len(x)))
    return str(len(changes)) + " " + clip(" | ".join(changes), limit)


def inspect(args, sid):
    root = args.run
    case = root / "gen/cases" / sid
    probes = read_json(case / "frozen.json")["probes"]
    events = read_json(root / f"eval/cases/{sid}/observations.json")
    print("\n", sid, "portfolio", portfolio_id(root / "gen", sid, events)[:12])
    previous = context(sid, args.history)
    if args.failures is not None:
        benchmark(sid, args.failures)
    plans = read_json(case / "agentic_construct/selection.json")
    for row in audit_slots(
        case, allow_fewer=True, model=read_json(root / "gen/plan.json")["model"]
    ):
        slot, rank = row["slot_rank"], row["construct_rank"]
        if args.slots and slot not in args.slots:
            continue
        if args.slots and not args.grep:
            print("plan", json_text(plans[slot - 1]))
        if not rank:
            print(slot, row["status"], row["align_status"])
            continue
        probe, result = probes[rank - 1], events[rank - 1]
        if result["exec_dir"] != probe["exec_dir"] or result["construct_rank"] != rank:
            raise ValueError(f"{sid} slot {slot} replay mismatch")
        original = probe["delivered_graft_ev"]
        d, r = result["delivered_graft_ev"], result["reference_graft_ev"]
        shared = terms(probe["stage3_body"]) & previous
        words = ",".join(sorted(shared, key=lambda x: (-len(x), x))[:4])
        print(
            f"{slot}/{rank}",
            result["evidence_id"][:12],
            probe["test_id"],
            "~" + words,
            end=" ",
        )
        if not result["delivered_valid"] or not result["ref_valid"]:
            print(result["delivered_status"], result["ref_status"], end=" ")
        if args.grep:
            print()
            for i, line in enumerate(probe["stage3_body"].splitlines(), 1):
                if args.grep.search(line):
                    print(i, clip(line.strip(), args.limit))
            for key, event in (("D0", original), ("D", d), ("R", r)):
                text = json_text(event)
                start = end = 0
                for m in args.grep.finditer(text):
                    begin = max(0, m.start() - 65)
                    if begin > end and end:
                        print(key, text[start:end])
                    if begin > end:
                        start = begin
                    end = m.end() + 80
                if end:
                    print(key, text[start:end])
        elif args.slots:
            print("\n", probe["stage3_imports"], probe["stage3_body"], sep="\n")
            for name, value in (("D0", original), ("D", d), ("R", r)):
                print(name, clip(json_text(value), args.limit))
        else:
            limit = args.limit if args.limit is not None else 215
            original, d, r = map(strip_epoch_ms, (original, d, r))
            replica = preview(d, original, previous, limit)
            delta = preview(d, r, previous, limit)
            print(
                "D0=D" if replica == "=" else "D→D0 " + replica,
                "D=R " + clip(json_text(d), limit) if delta == "=" else "D→R " + delta,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("cases", nargs="*", help="case IDs, e.g. S030 S045")
    parser.add_argument(
        "--batch", choices=list("abcd"), help="existing adjudication partition"
    )
    parser.add_argument(
        "--slots",
        nargs="+",
        type=int,
        help="full plan, program and events for original slots",
    )
    parser.add_argument(
        "--limit", type=int, help="max characters per comparison or event, 0 for all"
    )
    parser.add_argument(
        "--grep",
        type=lambda s: re.compile(s, re.IGNORECASE),
        help="show matching code lines and raw event excerpts",
    )
    parser.add_argument(
        "--history", action="store_true", help="display previous direct evidence notes"
    )
    parser.add_argument(
        "--failures",
        nargs="*",
        type=int,
        help="show numbered benchmark failures in full",
    )
    args = parser.parse_args()
    if args.batch:
        args.cases.extend(
            line.split("\t")[0]
            for line in (NOTES / f"{args.batch}.tsv").read_text().splitlines()[1:]
        )
    if not args.cases:
        parser.error("specify one or more case IDs or --batch")
    for sid in args.cases:
        inspect(args, sid)
