"""Read a frozen portfolio and paired observations without suggesting a verdict."""

import argparse
import csv
import json
from pathlib import Path

from eviweave.artifacts import read_json


def json_text(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def show(root, case, rank, limit):
    probes = read_json(root / "gen/cases" / case / "frozen.json")["probes"]
    with (root / "reviews.tsv").open() as stream:
        ids = [
            r["evidence_id"]
            for r in csv.DictReader(stream, delimiter="\t")
            if r["case"] == case
        ]
    print(case, "portfolio", ids[0][:12])
    directory = root / "eval/cases" / case
    with (directory / "diff.tsv").open() as stream:
        diff = list(csv.DictReader(stream, delimiter="\t"))
    for q, d in zip(probes, diff, strict=True):
        n = q["construct_rank"]
        assert d["evidence_id"] == ids[n]
        if rank and n not in rank:
            continue
        print(
            n,
            "slot",
            q["slot_rank"],
            ids[n][:12],
            q["test_id"],
            "D0=D",
            d["D_reproduced"],
            "D/R",
            d["D"],
            d["R"],
        )
        if rank:
            record = read_json(directory / f"{n:02d}/observation.json")
            print(q["stage3_imports"], q["stage3_body"], sep="\n")
            for key, val in [
                ("D0", q["delivered_graft_ev"]),
                ("D", record["delivered_graft_ev"]),
                ("R", record["reference_graft_ev"]),
            ]:
                print(key, json_text(val)[:limit])
        elif d["D_to_R"] in ("equal", "ungraded"):
            print(d["D_to_R"], json_text(q["delivered_graft_ev"])[:limit])
        else:
            print(d["D_to_R"][:limit])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("cases", nargs="+")
    parser.add_argument("--ranks", nargs="+", type=int)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    for case in args.cases:
        show(args.run, case, args.ranks, args.limit or (2500 if args.ranks else 230))
