"""Freeze an interrupted planning batch when the only failures are model replies.

The raw plan is immutable. A malformed answer voids the entire delivery. No
other slot or delivery can replace it, and the resulting plan makes no calls.
"""

import argparse
import os
from pathlib import Path

from eviweave.agent_tools import parse_json_reply
from eviweave.artifacts import read_json, write_json
from eviweave.transfer import malformed_uses


def rejection(stage):
    choice = read_json(stage / "response.json")["choices"][0]
    if choice["finish_reason"] == "length":
        return "length"
    try:
        parsed = parse_json_reply(choice["message"]["content"])
    except ValueError as error:
        return str(error)
    if stage.name == "uses" and (issue := malformed_uses(parsed)):
        return issue
    raise ValueError(f"{stage}: missing result cannot be attributed to invalid JSON")


def close(plan, out):
    meta = read_json(plan / "plan.json")
    failures = {}
    for sid in meta["cases"]:
        case = plan / "cases" / sid
        if (case / "selection.json").exists():
            continue
        stage = next(
            k for k in reversed(meta["stages"]) if (case / k / "response.json").exists()
        )
        failures[sid] = {"stage": stage, "reason": rejection(case / stage)}
    if not failures:
        raise ValueError("Use the complete original plan")
    out.mkdir(parents=True)
    write_json(out / "plan.json", dict(meta, failures=failures, source=str(plan)))
    for sid in meta["cases"]:
        src = plan / "cases" / sid
        dst = out / "cases" / sid
        if sid in failures:
            write_json(
                dst / "selection.json",
                [
                    {"rank": i, "invalid": f"plan rejected: {failures[sid]}"}
                    for i in range(1, 11)
                ],
            )
        else:
            dst.parent.mkdir(exist_ok=True)
            dst.symlink_to(os.path.relpath(src, dst.parent), target_is_directory=True)
            continue
        for file in ("checkpoint.json", "evidence.json"):
            (dst / file).symlink_to(os.path.relpath(src / file, dst))
    print(failures)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    close(args.plan, args.out)
