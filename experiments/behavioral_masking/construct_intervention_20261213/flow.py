"""Audit which real links reach a single writer, labeled only after execution."""

import argparse
import re
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_intervention_20261213.sources import (
    ARMS,
    counts,
    table,
)
from experiments.behavioral_masking.construct_transfer_20261212.groups import rows


def trace(run, case, links, representative):
    folder = run / "gen/cases" / case / "agentic_construct"
    fragments = read_json(run / "plan/cases" / case / "evidence.json")["fragments"]
    lengths = {f["uid"]: len(f["text"]) for f in fragments}
    for q in read_json(folder / "selection.json"):
        if "invalid" in q:
            continue
        slot = q["rank"]
        path = folder / f"exec/slot_{slot:02d}/agent/turn_01_request.json"
        text = read_json(path)["messages"][1]["content"]
        shown = set(map(int, re.findall(r"^--- U(\d+) ", text, re.MULTILINE)))
        cited = set(q["source_ids"])
        chosen = {j for j, pair in links.items() if pair <= cited}
        together = {
            j for j in chosen if any(links[j] <= set(r["sources"]) for r in q["basis"])
        }
        visible = {j for j in together if links[j] <= shown}
        direct = (
            representative["judgment"] == "direct"
            and str(slot) == representative["slot_rank"]
        )
        yield {
            "case": case,
            "arm": run.name,
            "slot": slot,
            "cited_whole": sum(lengths[i] <= 1550 for i in shown & cited),
            "cited_excerpt": sum(lengths[i] > 1550 for i in shown & cited),
            "cited_summary_only": len(cited - shown),
            "union": int(bool(chosen)),
            "one_use": int(bool(together)),
            "both_displayed": int(bool(visible)),
            "edge_ranks": ",".join(map(str, sorted(visible))),
            "direct": int(direct),
            "direct_both": int(direct and bool(visible)),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    plan = args.batch / "real/plan"
    current = Path(read_json(plan / "plan.json")["checks"])
    previous = Path(
        "results/behavioral_masking/20261212_construct_transfer_real_n37_r13/plan"
    )
    processes = Counter()
    changes, records = [], []
    for case in read_json(plan / "plan.json")["cases"]:
        origin = read_json(plan / "cases" / case / "evidence.json")
        old = read_json(previous / "cases" / case / "evidence.json")["checks"]
        index = read_json(current / f"{case}.json")
        assert index["text"] == origin["checks"]
        processes.update(
            r["status"] for refs in index["processes"].values() for r in refs
        )
        change = {"case": case, "changed": int(old != index["text"])}
        for k, body in (("old", old), ("new", index["text"])):
            headers = re.findall(r"^\[step \d+,.*\]$", body, re.MULTILINE)
            change[k + "_edits"] = sum(", edit " in h for h in headers)
            change[k + "_runner"] = sum(h.endswith(", runner]") for h in headers)
        changes.append(change)
    reps = defaultdict(list)
    for arm in ARMS:
        run = args.batch / arm
        for rep in rows(run / "score/evidence.tsv"):
            case = rep["case"]
            origin = read_json(plan / "cases" / case / "evidence.json")
            links = {p["rank"]: {p["A"], p["B"]} for p in origin["links"]}
            slots = list(trace(run, case, links, rep))
            assert sum(q["direct"] for q in slots) == (rep["judgment"] == "direct")
            records.extend(slots)
            reps[arm].extend(slots)
    args.out.mkdir(parents=True)
    table(args.out / "history.tsv", changes)
    table(args.out / "writers.tsv", records)
    summary = {
        "history": counts(changes),
        "processes": processes,
        "writers": {a: counts(r) for a, r in reps.items()},
    }
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
