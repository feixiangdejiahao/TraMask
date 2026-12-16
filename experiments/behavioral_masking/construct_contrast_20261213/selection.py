"""Compare two allocations of a frozen discovery table, without combining scores."""

import argparse
from collections import Counter
from math import comb
from pathlib import Path
from statistics import mean

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_guided_20261213.compare import by_case
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_r13_p0_20261213.audit import prompt


def picks(src):
    return {
        q["rank"]: q["row_ids"]
        for q in read_json(src / "selection.json")
        if "invalid" not in q
    }


def position(row, other):
    if any(ids[0] == row for ids in other.values()):
        return "primary"
    if any(row in ids for ids in other.values()):
        return "auxiliary"
    return "absent"


def compare(model, fixed):
    roots = {"contrast": model, "interleave": fixed}
    if (model / "gen/program.txt").read_text() != (
        fixed / "gen/program.txt"
    ).read_text():
        raise ValueError("different writer instructions")
    marks = {k: by_case(root / "score/evidence.tsv") for k, root in roots.items()}
    times = read_json(model / "gen/timing.json")["cases"]
    rejected = read_json(model / "plan/plan.json")["rejected_views"]
    pairs = []
    for sid in sorted(times):
        paths = {k: root / "plan/cases" / sid for k, root in roots.items()}
        a, b = paths.values()
        for name in ("evidence.json", "checkpoint.json"):
            if read_json(a / name) != read_json(b / name):
                raise ValueError(f"{sid} different {name}")
        failed = rejected.get(sid, {})
        proposals = []
        if len(failed) < 3:
            proposals = read_json(a / "suggestions.json")
            if proposals != read_json(b / "suggestions.json"):
                raise ValueError(f"{sid} different candidates")
        choices = {k: picks(path) for k, path in paths.items()}
        x, y = choices.values()
        if y != {i: [i] for i in range(1, min(10, len(proposals)) + 1)}:
            raise ValueError(f"{sid} incorrect fixed selection")
        shared = [(slot, rows[0]) for slot, rows in x.items() if rows[0] in y]
        identical = [
            row
            for slot, row in shared
            if prompt(model, sid, slot) == prompt(fixed, sid, row)
        ]
        record = {
            "case": sid,
            "candidates": len(proposals),
            "contrast_slots": len(x),
            "interleave_slots": len(y),
            "merged_slots": sum(len(rows) > 1 for rows in x.values()),
            "shared_primaries": len(shared),
            "same_writer_input": len(identical),
            "selector_s": times[sid]["planned"] - times[sid]["views_ready"],
        }
        for kind, other in (("contrast", y), ("interleave", x)):
            mark = marks[kind][sid]
            direct = mark["judgment"] == "direct"
            row = choices[kind][int(mark["slot_rank"])][0] if direct else None
            record.update(
                {
                    kind: mark["judgment"],
                    kind + "_row": row,
                    kind + "_view": proposals[row - 1]["view"] if direct else "",
                    kind + "_in_other": position(row, other) if direct else "",
                    kind + "_same_prompt": int(row in identical) if direct else "",
                }
            )
        pairs.append(record)
    return pairs


def summary(rows):
    hits = {
        arm: {row["case"] for row in rows if row[arm] == "direct"}
        for arm in ("contrast", "interleave")
    }
    x, y = hits.values()
    n = len(x ^ y)
    smaller = min(len(x - y), len(y - x))
    return {
        "cases": len(rows),
        "both": sorted(x & y),
        "contrast_only": sorted(x - y),
        "interleave_only": sorted(y - x),
        "neither": sorted({r["case"] for r in rows} - (x | y)),
        "paired_exact_two_sided": min(
            1, 2 * sum(comb(n, i) for i in range(smaller + 1)) / 2**n
        ),
        "total": {
            k: sum(r[k] for r in rows)
            for k in (
                "candidates",
                "contrast_slots",
                "interleave_slots",
                "merged_slots",
                "shared_primaries",
                "same_writer_input",
            )
        },
        "mean_post_view_planning_s": mean(r["selector_s"] for r in rows),
        "representative_primary_in_other": {
            arm: Counter(r[arm + "_in_other"] for r in rows if r["case"] in cases)
            for arm, cases in hits.items()
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contrast", type=Path)
    parser.add_argument("interleave", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    pairs = compare(args.contrast, args.interleave)
    args.out.mkdir(parents=True)
    table(args.out / "cases.tsv", pairs)
    write_json(args.out / "summary.json", summary(pairs))
