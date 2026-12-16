"""Run each frozen two-row probe on the delivery twice, then on the reference."""

import argparse
import csv
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from experiments.behavioral_masking.relation_sufficiency_20261213.replay import (
    INPUTS,
    KEYS,
    execute,
)
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)

SIDES = {"D0": "delivered", "D": "delivered", "R": "reference"}


def summarize(key, code, runs):
    """Report raw equality only for named rows that got beyond setup."""
    row = dict(zip(KEYS, key, strict=True))
    row["code_sha256"] = hashlib.sha256(code.encode()).hexdigest()
    for side, (_, stats, _) in runs.items():
        row.update({f"{side}_{k}": v for k, v in stats.items()})
    row["runnable"] = all(stats["native_ok"] for _, stats, _ in runs.values())
    row["named"] = all(stats["parse"] == "ok" for _, stats, _ in runs.values())

    for name in INPUTS:
        ready = {
            side
            for side, (obs, _, rows) in runs.items()
            if obs["status"] == "ok"
            and rows
            and rows[name]["phase"] in ("observed", "operation", "read")
        }
        row[name + "_reproduced"] = (
            typed_equal(runs["D0"][2][name], runs["D"][2][name])
            if {"D0", "D"} <= ready
            else None
        )
        row[name + "_raw_diff"] = (
            not typed_equal(runs["D"][2][name], runs["R"][2][name])
            if {"D", "R"} <= ready
            else None
        )
    diffs = [row[name + "_raw_diff"] for name in INPUTS]
    row["raw_diff"] = any(diffs) if None not in diffs else None
    return row


def run(generation_root, out, workers, *, delivered=None):
    probes = {}
    directories = {}
    for item in read_json(generation_root / "frozen.json"):
        key = tuple(item[name] for name in KEYS)
        if key in probes:
            raise ValueError(f"Duplicate frozen trial {key}")
        sid, rank, repeat, arm = key
        probes[key] = item["code"]
        directories[key] = out / sid / f"P{rank}" / str(repeat) / arm
    cases = {key[0] for key in probes}
    if delivered is None:
        history, _ = load_evaluation_context()
        sides = SIDES
        slots = {
            (sid, side): slot_for(sid, side, history)
            for sid in cases
            for side in set(sides.values())
        }
    else:
        sides = {"D0": "delivered", "D": "delivered"}
        slots = {
            (sid, "delivered"): delivered[sid]["__delivered_slot__"] for sid in cases
        }
    start = time.monotonic()
    out.mkdir(parents=True)
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (key, label): pool.submit(
                execute, directories[key], label, slots[key[0], side], code
            )
            for label, side in sides.items()
            for key, code in probes.items()
        }
        for key, code in probes.items():
            runs = {label: jobs[key, label].result() for label in sides}
            write_json(
                directories[key] / "observation.json",
                {side: obs for side, (obs, _, _) in runs.items()},
            )
            row = summarize(key, code, runs)
            rows.append(row)
            print(
                *key, *(row[s + "_status"] for s in sides), row["raw_diff"], flush=True
            )
    with (out / "summary.tsv").open("x") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=rows[0] if rows else KEYS,
            delimiter="\t",
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(rows)
    write_json(
        out / "summary.json",
        {
            "source": str(generation_root.resolve()),
            "workers": workers,
            "sides": sides,
            "seconds": round(time.monotonic() - start, 3),
            "trials": len(rows),
            "runnable": sum(r["runnable"] for r in rows),
            "named": sum(r["named"] for r in rows),
            "both_rows_comparable_D_R": sum(r["raw_diff"] is not None for r in rows),
            "raw_differences": sum(r["raw_diff"] is True for r in rows),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generation_root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    run(args.generation_root, args.out, args.workers)
