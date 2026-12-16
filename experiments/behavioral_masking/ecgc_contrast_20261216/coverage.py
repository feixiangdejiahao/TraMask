"""Count evidence actually present at calls before ranking, without reading labels."""

import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.observation_gaps import HOSTS
from experiments.behavioral_masking.ecgc_joint_20261216.materials import PANEL, inputs


def inspect(item):
    key, row = item
    args, _, obs = inputs(key, row["external"])
    index = Uses(*args[:5], obs)
    calls = {
        c
        for p in index.routes
        for c in p.calls
        if c[0].startswith("U") and index.uses[c[0]]["kind"] in HOSTS
    }
    stats = Counter(routes=len(index.routes), reachable=len(calls))
    for pos, edges in index.dependencies.items():
        for kind, role, other in edges:
            stats[kind] += 1
            stats["dependencies"] += 1
            stats["on_paths"] += int(pos in calls)
    return key, dict(stats)


if __name__ == "__main__":
    output = Path(sys.argv[1])
    output.mkdir()
    rows = read_json(PANEL / "summary.json")
    with ProcessPoolExecutor(5) as pool:
        data = dict(pool.map(inspect, rows.items()))
    write_json(output / "cases.json", data)
    stats = {}
    for group, flag in (("dev", False), ("external", True)):
        s = Counter()
        active = Counter()
        for k, c in data.items():
            if rows[k]["external"] == flag:
                s.update(c)
                active.update(a for a, n in c.items() if n)
        stats[group] = {"counts": s, "deliveries": active}
    write_json(output / "summary.json", stats)
