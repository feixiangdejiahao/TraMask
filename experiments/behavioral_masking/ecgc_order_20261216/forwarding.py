"""Compare direct returns with a conservative local-constant def-use step."""

import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.combination_guidance import program_workspace
from eviweave.value_routes import _returns
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.ecgc_intervention_20261215.dev import FLOW, data
from experiments.behavioral_masking.ecgc_order_20261216.perturb import (
    EDITS,
    PREFIX,
    ROOT,
    index_pair,
)


def routes(index):
    return {
        mode: [
            {
                "at": e.at,
                "donor": e.donor,
                "before": e.delta.before,
                "after": e.delta.after,
                "read": e.read,
            }
            for e in _returns(index, follow_constants=enabled)
        ]
        for mode, enabled in (("direct", False), ("forward", True))
    }


def profile(key):
    if key.startswith("S"):
        pool, ws, _, _, _, observed = data(FLOW, key)
        programs, sites, prior, issue = (
            pool[k] for k in ("material", "sites", "prior", "issue")
        )
    else:
        ws, programs, sites, prior, issue, _ = read(
            ROOT / (PREFIX + "catalog_r01") / key / "catalog.pkl.gz"
        )
        observed = {}
    index = Uses(
        program_workspace(ws, programs, sites), programs, sites, prior, issue, observed
    )
    return key, routes(index)


def main(out):
    out.mkdir()
    sid = "S020"
    original = read_json(ROOT / "20261216_ecgc_order_perturb_r01" / "perturb.json")[sid]
    pool = data(FLOW, sid)[0]
    records = {
        side: pool["material"][ref["index"]]
        for side, ref in original["sources"].items()
    }
    cases = {}
    for name, side, before, after in [("original", "A", "", "")] + EDITS[sid]:
        pair = {
            s: (
                r["path"],
                r["text"].replace(before, after) if s == side else r["text"],
                r["kind"],
            )
            for s, r in records.items()
        }
        cases[name] = routes(index_pair(pool["issue"], pair))
    write_json(out / "controlled.json", cases)
    dev = read_json(ROOT / (PREFIX + "domain_r03/summary.json"))
    ext = read_json(ROOT / (PREFIX + "broad_r04/summary.json"))
    with ProcessPoolExecutor(4) as workers:
        results = dict(workers.map(profile, [*dev, *ext]))
    write_json(out / "corpus.json", results)
    print({k: [len(v["direct"]), len(v["forward"])] for k, v in cases.items()})
    print(
        {
            k: [len(v["direct"]), len(v["forward"])]
            for k, v in results.items()
            if any(v.values())
        }
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
