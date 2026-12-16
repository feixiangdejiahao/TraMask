"""Isolate source-number visibility in a second planning pass. No writer calls."""

import argparse
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.transfer import selection
from experiments.behavioral_masking.construct_transfer_20261212.close_plan import (
    rejection,
)


def without_sources(request):
    text = request["messages"][1]["content"]
    request["messages"][1]["content"], n = re.subn(
        r'^(R\d+\. \{)"sources": \[[\d, ]*\], ', r"\1", text, flags=re.MULTILINE
    )
    return n


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    args = parser.parse_args()
    base = args.batch / "real/plan"
    plan = args.batch / "id_pilot/plan"
    plan.mkdir(parents=True)
    meta = read_json(base / "plan.json")
    write_json(plan / "plan.json", dict(meta, method="no_source_numbers"))

    def run(s):
        orig, dest = base / "cases" / s, plan / "cases" / s
        dest.mkdir(parents=True)
        for name in ("uses", "suggestions.json", "evidence.json"):
            (dest / name).symlink_to(os.path.relpath(orig / name, dest))
        suggestions = read_json(dest / "suggestions.json")
        req = read_json(orig / "design/request.json")
        if without_sources(req) != len(suggestions):
            raise ValueError(f"{s}: number of catalog rows changed")
        system, user = req["messages"]
        folder = dest / "design"
        try:
            reply = llm.complete(
                system["content"],
                user["content"],
                folder,
                root=Path.cwd(),
                timeout=540,
                thinking=False,
                reasoning_effort="low",
            )
        except ValueError:
            if not (folder / "response.json").exists():
                raise
            return rejection(folder)
        if read_json(folder / "request.json") != req:
            raise ValueError(f"{s}: model configuration changed")
        questions = selection(reply, read_json(dest / "evidence.json"), suggestions)
        write_json(dest / "selection.json", questions)
        print(s, len(questions), flush=True)

    with ThreadPoolExecutor(max_workers=meta["workers"]) as pool:
        errors = dict(zip(meta["cases"], pool.map(run, meta["cases"]), strict=True))
    write_json(
        plan / "summary.json", {"failures": {s: e for s, e in errors.items() if e}}
    )


if __name__ == "__main__":
    main()
