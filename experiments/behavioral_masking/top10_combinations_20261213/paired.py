"""Two paired Trace calls per case with a non-empty cross-pair menu."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.pair_contrasts import cross_pair_contrasts
from experiments.behavioral_masking.construct_contrast_20261213.hints import trial
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)

RULE = """Keep considering each original P on its own. You may also transfer one observed argument across two different P's into a new consumer or read. Check that the bindings and timing are compatible. Cite the host P. Ignore irrelevant matches. """
SEARCH = {
    "open": "Find such transfers yourself among the supplied pairs.",
    "menu": "For transfers between different P's only consider the listed candidate calls. They are syntactic suggestions, never proof of a common receiver.",
}


def requests(src, choices):
    original = read_json(src / "trace/request.json")
    system, body = [m["content"] for m in original["messages"]]
    system = system.replace(
        "Give 12-15 distinct experiments", "Give exactly 10 distinct experiments"
    )
    menu = "\n\nCANDIDATE TRANSFERS BETWEEN PAIRS (P.side@line)\n" + "\n".join(
        f"{c['left']} {json.dumps(c['a'])} vs {c['right']} {json.dumps(c['b'])}"
        for c in choices
    )
    return {
        arm: (
            RULE + text + "\n\n" + system,
            body + (redact(menu) if arm == "menu" else ""),
        )
        for arm, text in SEARCH.items()
    }


def run(source, out):
    out.mkdir(parents=True)
    cases, inventory = {}, {}
    for src in sorted((source / "plan/cases").iterdir()):
        pairs = read_json(src / "evidence.json")["pairs"]
        item = cross_pair_contrasts(pairs)
        inventory[src.name] = dict(delivered=len(pairs), **item)
        if item["choices"]:
            cases[src.name] = requests(src, item["choices"])
    write_json(out / "inventory.json", inventory)
    write_json(
        out / "protocol.json",
        {
            "cases": list(cases),
            "source": str(source),
            "arms": SEARCH,
            "scope": "Trace only",
            "concurrent_cases": 6,
        },
    )
    rows = []
    with ThreadPoolExecutor(12) as pool:
        for start in range(0, len(cases), 6):
            jobs = []
            for i, sid in enumerate(list(cases)[start : start + 6]):
                for arm in ["open", "menu"] if i % 2 else ["menu", "open"]:
                    folder = out / sid / arm
                    future = pool.submit(trial, folder, *cases[sid][arm])
                    jobs.append((sid, arm, folder, future))
            for sid, arm, folder, future in jobs:
                error = future.result()
                request = read_json(folder / "request.json")
                if request["model"] != "ds/deepseek-flash" or set(request) & {
                    "thinking",
                    "reasoning_effort",
                }:
                    raise ValueError(f"{folder}: wrong model or effort")
                row = {"case": sid, "arm": arm, "error": error}
                rows.append(row)
                print(row, flush=True)
    table(out / "requests.tsv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.source, args.out)
