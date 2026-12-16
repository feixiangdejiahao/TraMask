"""Contemporaneous paired Trace requests, changing only the static hint block."""

import argparse
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.llm import MODEL
from experiments.behavioral_masking.construct_contrast_20261213.hints import (
    block,
    trial,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import table


def pair(src):
    request = read_json(src / "trace/request.json")
    if request["model"] != MODEL or set(request) & {"thinking", "reasoning_effort"}:
        raise ValueError(f"{src}: inconsistent model or effort")
    text = request["messages"][1]["content"]
    hints = read_json(src / "evidence.json")["hints"]
    if not any(hints.values()):
        if "TENTATIVE STATIC LINKS" in text:
            raise ValueError(f"{src}: unexpected static links")
        return None
    paragraph = block(hints)
    if text.count(paragraph) != 1:
        raise ValueError(f"{src}: static links not uniquely identified")
    return request, text.replace(paragraph, "")


def measure(root, out):
    out.mkdir(parents=True)
    sources = {p.name: pair(p) for p in sorted((root / "plan/cases").iterdir())}
    cases = [sid for sid, data in sources.items() if data]
    rng = random.Random(20261213)
    labels = {s: rng.choice(["x", "y"]) for s in cases}
    write_json(
        out / "protocol.json",
        {
            "source": str(root),
            "with_hints": labels,
            "excluded": sorted(set(sources) - set(cases)),
        },
    )

    def run_case(index, sid):
        original, stripped = sources[sid]
        system, text = [m["content"] for m in original["messages"]]
        pending = []
        for keep in [True, False] if index % 2 else [False, True]:
            label = labels[sid] if keep else "xy".replace(labels[sid], "")
            folder = out / sid / label
            user = text if keep else stripped
            future = pool.submit(trial, folder, system, user)
            pending.append((folder, user, future))
        rows = []
        for folder, user, future in pending:
            error = future.result()
            seen = read_json(folder / "request.json")
            if seen["messages"][1]["content"] != user:
                raise ValueError(f"{folder}: wrong text")
            seen["messages"][1]["content"] = text
            if seen != original:
                raise ValueError(f"{folder}: other changes")
            rows.append({"case": sid, "label": folder.name, "error": error})
        print(sid, rows, flush=True)
        return rows

    with ThreadPoolExecutor(12) as pool, ThreadPoolExecutor(6) as workers:
        rows = workers.map(run_case, range(len(cases)), cases)
        table(out / "requests.tsv", [r for group in rows for r in group])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    measure(args.source, args.out)
