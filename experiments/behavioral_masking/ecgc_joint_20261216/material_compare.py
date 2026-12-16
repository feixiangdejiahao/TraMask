"""Compare delivered material identities against frozen inputs before any path scoring."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.combination_pool_20261215.project import (
    read as load,
)
from experiments.behavioral_masking.ecgc_joint_20261216.materials import (
    FLOW,
    PANEL,
    ROOT,
    inputs,
)


def overlap(x, y):
    shared = len(set(x) & set(y))
    return {
        "old": len(x),
        "new": len(y),
        "shared": shared,
        "set_changed": int(set(x) != set(y)),
        "order_changed": int(x != y),
    }


def compare(args):
    sid, external, frozen, root = args
    (ws, programs, sites, prior, issue, _), _, obs = inputs(sid, external, root)
    assert len(programs) == len(sites)
    assert all(
        q["origin"] in ("component_grafts", "control")
        and q["marginal_gain"] > 0
        and q["marginal_gain"] == int(q["marginal_gain"])
        for q in prior
    )
    assert len({q["B"] for q in prior}) == len(prior) <= 10
    if external:
        _, previous, _, before, prompt, _ = load(frozen)
        assert not obs
        obs_same = True
    else:
        pool = load(frozen)
        previous, before, prompt = pool["material"], pool["prior"], pool["issue"]
        old = Path(read(FLOW / "inputs.json")["observed"]) / sid
        ids = read(old / "ids.json")
        traces = {ids[i]: rows for i, rows in read(old / "observed.json").items()}
        obs_same = traces == {programs[i]["id"]: rows for i, rows in obs.items()}
    assert prompt == issue
    old_uses = read(ROOT / "20261216_ecgc_paths_domain_r06" / sid / "uses.json")

    def names(rows, prefix):
        return [r["id"] for r in rows if r["label"][0] in prefix]

    def pairs(rows):
        return [(r["A"], r["B"]) for r in rows]

    return sid, {
        "programs": overlap([r["id"] for r in previous], [r["id"] for r in programs]),
        "prior": overlap(pairs(before), pairs(prior)),
        "hosts": overlap(names(old_uses, "U"), names(ws["uses"], "U")),
        "neighbors": overlap(names(old_uses, "X"), names(ws["uses"], "X")),
        "all_uses": overlap(names(old_uses, "UX"), names(ws["uses"], "UX")),
        "delivery": {
            "external": int(external),
            "observations_changed": int(not obs_same),
            "with_prior": int(bool(prior)),
            "with_old_prior": int(bool(before)),
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--root", type=Path, default=PANEL)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args()
    src = read(FLOW / "inputs.json")
    pool = read(Path(src["panel"]) / "sources.json")
    existing = ROOT / "20261215_ecgc_completion_catalog_r01"
    rows = []
    for sid, row in read(
        ROOT / "20261216_ecgc_paths_domain_r06" / "summary.json"
    ).items():
        if args.only and sid not in args.only:
            continue
        external = row["external"]
        frozen = (
            existing / sid / "catalog.pkl.gz"
            if external
            else Path(pool[sid]) / "pool.pkl.gz"
        )
        rows.append((sid, external, frozen, args.root))
    args.out.mkdir()
    with ProcessPoolExecutor(6) as workers:
        results = dict(workers.map(compare, rows))
    summary = {}
    for name, ext in (("dev", False), ("external", True)):
        sample = [results[k] for k, e, *_ in rows if e == ext]
        if sample:
            summary[name] = {"cases": len(sample)}
            for key in sample[0]:
                tally = Counter()
                for row in sample:
                    tally.update(row[key])
                summary[name][key] = dict(tally)
    save(args.out / "details.json", results)
    save(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
