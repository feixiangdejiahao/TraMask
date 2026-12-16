"""Compare portfolio order with pool order and reversed ties using the live selector.

Use a program-only panel. No historical assessment labels are mapped by rank.
"""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.path_selection import _portfolio
from experiments.behavioral_masking.construct_format_20261215.report import save


def replay(root, key):
    folder = root / key
    pool = [
        dict(row, number=i)
        for i, row in enumerate(read_json(folder / "program.json"), 1)
    ]
    base = read_json(folder / "choices.json")

    def choose(candidates):
        return [c["number"] for c in _portfolio(candidates)]

    normal = choose(pool)
    # A historical panel may predate the current selector. Measure drift against
    # the actual choices without assuming old priorities or scoring new ranks.
    recorded = [
        c["path"]
        for c in base
        if "invalid" not in c and c["path"]["origin"] == "program"
    ]
    same = recorded == [pool[i - 1]["path"] for i in normal]
    opposite = sorted(
        reversed(pool), key=lambda r: (r["distinction_front"], r["front"])
    )
    return (
        {
            "default": normal,
            "reverse_ties": choose(opposite),
            "no_rotation": [c["number"] for c in pool[:10]],
        },
        len(pool),
        same,
    )


def evaluate(panel, out):
    cases = []
    totals = {}
    for key, stats in read_json(panel / "summary.json").items():
        selections, n, same = replay(panel, key)
        original = selections["default"]
        split = "external" if stats["external"] else "dev"
        for arm, order in selections.items():
            counts = {
                "unique": n,
                "top": len(original),
                "saturated": int(n > 10),
                "recorded_agrees": int(same),
                "changed_set": int(set(order) != set(original)),
                "changed_order_or_set": int(order != original),
            }
            cases.append(
                {"key": key, "split": split, "arm": arm, **counts, "positions": order}
            )
            totals.setdefault(split + "_" + arm, Counter()).update(counts)
    out.mkdir()
    save(out / "cases.tsv", cases)
    write_json(out / "summary.json", totals)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    evaluate(args.panel, args.out)


if __name__ == "__main__":
    main()
