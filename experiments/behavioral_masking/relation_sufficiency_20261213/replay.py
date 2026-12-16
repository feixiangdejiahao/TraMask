"""Replay each frozen script once per checkpoint. Raw differences require causal review."""

import argparse
import csv
import hashlib
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contracts import typed_equal
from eviweave.probe import named_rows, select_probe_event
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)
from research.v6_host_graft_20261206.exp_runtime import run_in_slot

SIDES = ("delivered", "reference")
INPUTS = ("original", "transferred")
KEYS = ("case", "rank", "repeat", "arm")


def execute(directory, side, slot, code):
    start = time.monotonic()
    native = run_in_slot(slot, side, code, directory / side, pool=None)
    elapsed = time.monotonic() - start
    event, status, _ = select_probe_event(native)
    observation = {
        "status": status,
        "native_ok": native["native_ok"],
        "event": event,
        "output": None if status == "container_error" else native["output"],
    }
    parse, rows = named_rows(event)
    stats = {
        "status": status,
        "returncode": native["returncode"],
        "native_ok": native["native_ok"],
        "seconds": round(elapsed, 3),
        "parse": parse,
        **{name + "_phase": rows[name]["phase"] if rows else "" for name in INPUTS},
    }
    return observation, stats, rows


def summarize(key, code, results):
    row = dict(zip(KEYS, key, strict=True))
    row["code_sha256"] = hashlib.sha256(code.encode()).hexdigest()
    for side, (_, stats, _) in results.items():
        row.update({f"{side}_{k}": v for k, v in stats.items()})
    row["runnable"] = all(stats["native_ok"] for _, stats, _ in results.values())
    row["named"] = all(stats["parse"] == "ok" for _, stats, _ in results.values())
    comparable = row["named"] and all(
        obs["status"] == "ok" for obs, _, _ in results.values()
    )
    d, r = (results[side][2] for side in SIDES)
    for name in INPUTS:
        row[name + "_raw_diff"] = (
            not typed_equal(d[name], r[name]) if comparable else None
        )
    row["raw_diff"] = (
        any(row[name + "_raw_diff"] for name in INPUTS) if comparable else None
    )
    return row


def run(generation_root, out, workers=6):
    probes = {}
    directories = {}
    for item in read_json(generation_root / "frozen.json"):
        key = tuple(item[field] for field in KEYS)
        if key in probes:
            raise ValueError(f"Duplicate frozen trial: {key}")
        sid, rank, repeat, arm = key
        directories[key] = out / sid / f"P{rank}" / str(repeat) / arm
        probes[key] = item["code"]
    history, _ = load_evaluation_context()
    slots = {
        (sid, side): slot_for(sid, side, history)
        for sid in {key[0] for key in probes}
        for side in SIDES
    }
    out.mkdir(parents=True)
    start = time.monotonic()
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = {
            (key, side): pool.submit(
                execute, directories[key], side, slots[key[0], side], code
            )
            for key, code in probes.items()
            for side in SIDES
        }
        for key, code in probes.items():
            results = {side: jobs[key, side].result() for side in SIDES}
            write_json(
                directories[key] / "observation.json",
                {side: results[side][0] for side in SIDES},
            )
            row = summarize(key, code, results)
            rows.append(row)
            print(
                *key, *(row[s + "_status"] for s in SIDES), row["raw_diff"], flush=True
            )
    with (out / "summary.tsv").open("x") as f:
        writer = csv.DictWriter(
            f, fieldnames=rows[0] if rows else KEYS, delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    write_json(
        out / "summary.json",
        {
            "source": str(generation_root.resolve()),
            "workers": workers,
            "seconds": round(time.monotonic() - start, 3),
            "trials": len(rows),
            "runnable": sum(r["runnable"] for r in rows),
            "named": sum(r["named"] for r in rows),
            "comparable": sum(r["raw_diff"] is not None for r in rows),
            "raw_differences": sum(r["raw_diff"] is True for r in rows),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("generation_root", type=Path)
    parser.add_argument("new_output_dir", type=Path)
    parser.add_argument("--workers", type=int, default=6, choices=range(4, 9))
    args = parser.parse_args()
    run(args.generation_root, args.new_output_dir, args.workers)
