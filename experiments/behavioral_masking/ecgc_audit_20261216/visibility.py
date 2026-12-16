"""After selection, intersect historic witness endpoints with current material and cards."""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)

ROOT = Path("results/behavioral_masking")
FINAL = ROOT / "20261216_ecgc_joint_final_r01"
EXTERNAL = ROOT / "20261216_ecgc_joint_external_r03"
DEVELOP = ROOT / "20261216_ecgc_joint_dev_r01"


def reference(key, old):
    if key.startswith("S"):
        archive = read(ROOT / "20261215_ew_replay_r03" / key / "delivery.json")
        return archive["uses"], archive["choices"]
    return read(Path(old["panel"]) / "workspace.json")["uses"], read(
        Path(old["ranking"]) / "choices.json"
    )


def match(key, old, side, pick):
    prior, rows = reference(key, old)
    c = rows[int(old["rank"]) - 1]
    assert c["rank"] == int(old["rank"])
    source = {m["label"]: m for m in prior}
    current = read(FINAL / key / "uses.json")

    def labels(k):
        part = source[c[k]]
        return {
            p["label"]
            for p in current
            if p["text"] == part["text"] and p["path"] == part["path"]
        }

    hosts = labels("host")
    donors = labels("donor")
    eligible = hosts & set(side["allowed"])
    result = {
        "key": key,
        "old_rank": c["rank"],
        "previous_origin": c["path"]["origin"],
        "old_host": c["host"],
        "old_donor": c["donor"],
        "host": sorted(hosts),
        "donor": sorted(donors),
        "both": int(bool(hosts and donors)),
        "allowed": int(bool(eligible and donors)),
        "selected_pair": int(
            any(t["host"] in hosts and t["donor"] in donors for t in pick)
        ),
    }
    for budget, names in side["budgets"].items():
        result["both_" + budget] = int(
            bool(eligible & names.keys() and donors & names.keys())
        )
    return {**result, **{k: c[k] for k in ("keep", "control", "variant", "read")}}


def main(trace, out):
    out.mkdir()
    meta = {
        r["key"]: r
        for r in read_rows(ROOT / "20261215_ecgc_all_report_r01/deliveries.tsv")
    }
    hist = {
        r["sid"]: r for r in read_rows(ROOT / "20261215_ew_ablation_r02/ablation.tsv")
    }
    dev = {r["case"]: r for r in read_rows(DEVELOP / "cases.tsv")}
    ext = {r["key"]: r for r in read_rows(EXTERNAL / "cases.tsv")}
    oldprog = {
        r["key"]: r
        for r in read_rows(ROOT / "20261216_ecgc_paths_coverage_r02/coverage.tsv")
    }
    details = {
        r["key"]: r
        for r in read_rows(ROOT / "20261216_ecgc_order_transfer_r01/cases.tsv")
    }
    targets = {
        r["key"]: r
        for r in read_rows(ROOT / "20261215_ecgc_all_outcomes_r03/targets.tsv")
    }
    rows = []
    wins = []
    sens = []
    seen = {}
    for inp in read_rows(trace / "cases.tsv"):
        key = inp["key"]
        program = read(FINAL / key / "choices.json")
        side = read(trace / key / "projections.json")
        external = key in ext
        m = details[key]
        if external:
            current = ext[key]
            old = meta[key]
            won = old["grade"] == "E"
            assert targets[key]["patch_sha256"] == old["patch_sha256"]
            verified = json.loads(current["verified"])
            main_hit = current["primary"]
        else:
            current = dev[key]
            old = hist[key]
            won = old["complete"] == "True"
            verified = json.loads(current["confirmed"])
            main_hit = ""
        seen[key] = set(verified)
        common = {
            "key": key,
            "split": "external" if external else "dev",
            "model": m["model"],
            "task": m["task"],
            "repository": m["repository"],
            "group": old["group"] if external else "dev",
            "language": m["language"],
            "grade": old["grade"] if external else "",
            "blocker": old["blocker"] if external else "",
            "old_any": int(won),
            "old_primary": int(old["basis"] == "target") if external else "",
            "intermediate": int(bool(json.loads(oldprog[key]["confirmed"]))),
            "current_any": int(bool(verified)),
            "current_primary": main_hit,
        }
        rows.append({**common, **inp})
        if won:
            w = match(key, old, side, program)
            wins.append({**common, "protocol": inp["protocol"], **w})
        for budget, vis in side["budgets"].items():
            pairs = side["pairs"]
            flows = set(map(tuple, side["flows"]))
            sens.append(
                {
                    "key": key,
                    "ext": int(external),
                    "budget": int(budget),
                    "protocol": inp["protocol"],
                    "shown": len(vis),
                    "client": len(set(side["allowed"]) & vis.keys()),
                    "count": len(pairs),
                    "both": sum(a in vis and b in vis for a, b in pairs),
                    "flow": sum(
                        a in vis and b in vis and (a, b) in flows for a, b in pairs
                    ),
                }
            )
    assert set(seen) == dev.keys() | ext.keys()
    save(out / "members.tsv", rows)
    save(out / "witnesses.tsv", wins)
    save(out / "budget.tsv", sens)
    by_key = {r["key"]: r for r in rows}
    by_fam = defaultdict(Counter)
    cases = defaultdict(set)
    confirmed = defaultdict(set)
    per_delivery = defaultdict(set)
    ranks = Counter()
    for p in read_rows(trace / "positions.tsv"):
        key = p["key"]
        rank = int(p["rank"])
        g = (by_key[key]["split"], p["family"])
        hit = rank in seen[key]
        by_fam[g].update(
            unique=1,
            selected=int(rank > 0),
            verified=int(hit),
            flow=int(rank > 0 and p["prior_flow"] == "1"),
        )
        if rank:
            cases[g].add(key)
            per_delivery[key].add(p["family"].split("/")[0])
            if hit:
                confirmed[g].add(key)
                ranks[key] += 1
    assert ranks == Counter({k: len(v) for k, v in seen.items()})
    save(
        out / "families.tsv",
        [
            dict(
                split=g[0],
                family=g[1],
                **v,
                deliveries=len(cases[g]),
                wins=len(confirmed[g]),
            )
            for g, v in sorted(by_fam.items())
        ],
    )
    write(out / "single_family.json", {k: sorted(v) for k, v in per_delivery.items()})


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
