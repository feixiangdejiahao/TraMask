"""Offline card-budget controls. No test labels or earlier answer texts are inputs."""

import sys
from concurrent.futures import ProcessPoolExecutor
from itertools import zip_longest
from pathlib import Path

from eviweave import open_paths
from eviweave import path_selection as ps
from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def bundles(key, ext, trace, dest):
    args, _, obs = inputs(key, ext)
    index = ps.Uses(*args[:5], obs, syntax_key=ps.syntax_key)
    panel = read(trace / key / "projections.json")
    sizes = {k: len(s) for k, s, _ in open_paths._materials(index, sys.maxsize)}
    current = panel["budgets"]["46000"]
    assert all(sizes[k] == n for k, n in current.items())
    hosts = set(panel["allowed"])
    pairs = list(map(tuple, panel["pairs"]))
    verified = set(map(tuple, panel["flows"]))
    eligible = [p for p in pairs if p[0] in hosts and set(p) <= sizes.keys()]
    clients = sorted(hosts & sizes.keys(), key=lambda k: (sizes[k], int(k[1:])))
    lanes = [
        sorted((k for k in sizes if k.startswith(ch)), key=lambda k: int(k[1:]))
        for ch in "UXD"
    ]

    def pack(priority, order):
        selected = {}
        left = 46000
        for group in [*priority, *((k,) for k in order)]:
            cost = sum(sizes[k] for k in set(group) - selected.keys())
            if cost <= left:
                selected.update({k: sizes[k] for k in group})
                left -= cost
        return selected

    reserve = [(k,) for k in clients[:1]]
    prior = sorted(eligible, key=lambda p: p not in verified)
    displays = {
        **panel["budgets"],
        "serial": pack([], (k for row in zip_longest(*lanes) for k in row if k)),
        "reserve": pack(reserve, sizes),
        "pairs": pack([*prior, *reserve], sizes),
    }
    write(dest / key / "panels.json", {"sizes": sizes, "displays": displays})
    for name, shown in displays.items():
        both = [(a, b) for a, b in pairs if a in shown and b in shown]
        yield {
            "key": key,
            "treatment": name,
            "chars": sum(shown.values()),
            "shown": len(shown),
            "hosts": len(hosts & shown.keys()),
            "pairs": len(both),
            "flows": sum(p in verified for p in both),
            "docs": sum(k.startswith("D") for k in shown),
            "links": len(set(open_paths._links(index, set(shown)))),
        }


def collect(job):
    return list(bundles(*job))


if __name__ == "__main__":
    trace, dest = map(Path, sys.argv[1:])
    dest.mkdir()
    jobs = [
        (x["key"], bool(int(x["ext"])), trace, dest)
        for x in read_rows(trace / "cases.tsv")
    ]
    with ProcessPoolExecutor(6) as workers:
        rows = [x for group in workers.map(collect, jobs) for x in group]
    save(dest / "panels.tsv", rows)
