"""Freeze one writer slot per submission for a matched format experiment."""

import argparse
import os
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def first_slots(source, dest):
    meta = read_json(source / "plan.json")
    dest.mkdir(parents=True)
    write_json(dest / "plan.json", meta)
    for s in meta["cases"]:
        src = source / "cases" / s
        dst = dest / "cases" / s
        write_json(dst / "selection.json", read_json(src / "selection.json")[:1])
        for filename in ("checkpoint.json", "evidence.json", *meta["stages"]):
            (dst / filename).symlink_to(os.path.relpath(src / filename, dst))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    first_slots(args.source, args.dest)
