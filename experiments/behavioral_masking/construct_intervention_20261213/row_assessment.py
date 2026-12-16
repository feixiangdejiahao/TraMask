"""Matched slot-one observation-format check. Does not score benchmark defects."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.experiment_input import ROW_FORMAT
from eviweave.probe import reported_row_phases
from experiments.behavioral_masking.construct_intervention_20261213.sources import (
    counts,
    table,
)


def slot(root, sid):
    case = root / "gen/cases" / sid
    folder = case / "agentic_construct/exec/slot_01/agent"
    req = read_json(folder / "turn_01_request.json")
    total = sum(
        read_json(f)["usage"]["total_tokens"]
        for f in folder.glob("turn_*_response.json")
    )
    probes = [
        r for r in read_json(case / "frozen.json")["probes"] if r["slot_rank"] == 1
    ]
    phases = reported_row_phases(probes[0]["delivered_graft_ev"]) if probes else []
    return req, {
        "admitted": len(probes),
        "any": int(any(p != "unreported" for p in phases)),
        "all": int(bool(phases) and "unreported" not in phases),
        "observed": int("observed" in phases),
        "tokens": total,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    records = []
    for sid in read_json(args.batch / "real/gen/plan.json")["cases"]:
        req, base = slot(args.batch / "real", sid)
        trial, example = slot(args.batch / "format", sid)
        req["messages"][0]["content"] += ROW_FORMAT
        if req != trial:
            raise ValueError(f"{sid}: requests differ beyond the observation example")
        records.append(
            {
                "case": sid,
                **{"base_" + k: v for k, v in base.items()},
                **{"example_" + k: v for k, v in example.items()},
            }
        )
    args.out.mkdir(parents=True)
    result = counts(records)
    table(args.out / "cases.tsv", records)
    write_json(args.out / "summary.json", result)
    print(result)


if __name__ == "__main__":
    main()
