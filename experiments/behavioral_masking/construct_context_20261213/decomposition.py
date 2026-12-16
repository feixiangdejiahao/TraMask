"""Count co-varying conditions without duplicating transfer directions."""

import argparse
from collections import defaultdict
from pathlib import Path

from eviweave.artifacts import read_json


def report(run):
    cells = defaultdict(set)
    groups = defaultdict(set)
    for file in sorted((run / "directed").glob("*.json")):
        programs = read_json(run / "cases" / file.name)["programs"]
        for rank, view in read_json(file).items():
            for row in view["contrasts"]:
                sides = tuple(tuple(row[k]) for k in ("hosts", "donors"))
                a, b = (view["sources"][side[0]]["program"] for side in sides)
                if a == b or any("declaration" in programs[i]["kind"] for i in (a, b)):
                    continue
                slots = set(row["varies"])
                labels = ["cross"]
                if any(k.startswith("arg") and k[3:].isdigit() for k in slots):
                    labels.append("argument")
                    if "result" in slots:
                        labels.append("argument_and_result")
                    if "receiver" in slots:
                        labels.append("argument_and_receiver")
                    if len(slots) == 1:
                        labels.append("argument_alone")
                if slots == {"result"}:
                    labels.append("result_alone")
                for label in labels:
                    cells[label].add((file.stem, rank, row["relation_index"]))
                    groups[label].add((file.stem, rank, tuple(sorted(sides))))
    print("condition\tcells\tendpoint_groups\tpairs\tcases")
    for label, units in sorted(cells.items()):
        print(
            label,
            len(units),
            len(groups[label]),
            len({u[:2] for u in units}),
            len({u[0] for u in units}),
            sep="\t",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    report(parser.parse_args().run)
