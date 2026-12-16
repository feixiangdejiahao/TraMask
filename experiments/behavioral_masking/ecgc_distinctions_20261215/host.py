"""Replay a frozen program with an explicitly recorded alternative project harness."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.execute import (
    SIDES,
    execute,
    load_evaluation_context,
    slot_for,
    summarize,
    KEYS,
)


def replay(item, plan, out):
    history, _ = load_evaluation_context()
    code = item["code"]
    out.mkdir()
    # Only the build and placement come from the archived project invocation.
    # The independently selected probe, side and checkpoint remain frozen.
    with ThreadPoolExecutor(3) as pool:
        futures = {}
        for key, side in SIDES.items():
            slot = slot_for(item["case"], side, history)
            fixture = read_json(plan / key / f"native_{key}" / "plan.json")
            assert fixture["checkpoint"] == slot["checkpoint"]
            for name in ("command", "workdir"):
                slot[name] = fixture[name]
            slot["files"][0]["destination"] = fixture["files"][0]["destination"]
            futures[key] = pool.submit(execute, out, key, slot, code)
        runs = {key: job.result() for key, job in futures.items()}
    write_json(
        out / "observation.json", {side: obs for side, (obs, _, _) in runs.items()}
    )
    summary = summarize(tuple(item[k] for k in KEYS), code, runs)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("frozen", type=Path)
    p.add_argument("sid")
    p.add_argument("plan", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    (item,) = (
        x for x in read_json(args.frozen / "frozen.json") if x["case"] == args.sid
    )
    replay(item, args.plan, args.out)
