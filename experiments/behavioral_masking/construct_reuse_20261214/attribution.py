"""Which new locations were cited? Count exposures, never infer causal credit."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.condition_selection_20261214.domain import rows
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save


def measure(base, new, replay, out):
    records, pairs = [], []
    totals = Counter()
    for d in rows(replay / "paired.tsv"):
        sid = d["case"]
        rel = Path("plan/cases") / sid
        left, right = (read_json(run / rel / "evidence.json") for run in (base, new))
        assert left["pairs"] == right["pairs"]
        assert left["relations"].keys() <= right["relations"].keys()
        changed = {
            int(n)
            for n, text in right["relations"].items()
            if left["relations"].get(n) != text
        }
        extra = set(right.get("complements", []))
        totals["pairs_changed"] += len(changed)
        totals["complementary_pairs"] += len(extra)
        totals["cases_with_complements"] += bool(extra)
        plan = read_json(new / rel / "selection.json")
        for n in sorted(changed):
            source = "complement" if n in extra else "operation"
            tags = {f"P{n}.A", f"P{n}.B"}
            cited_ranks = [i["rank"] for i in plan if n in i["pair_ranks"]]
            joint = [i["rank"] for i in plan if tags <= set(i["sides"])]
            before = left["relations"].get(str(n), "").splitlines()
            added = [
                line
                for line in right["relations"][str(n)].splitlines()
                if line not in before
            ]
            totals[source + "_cited_pairs"] += bool(cited_ranks)
            totals[source + "_joint_pairs"] += bool(joint)
            pairs.append(
                {
                    "case": sid,
                    "pair": n,
                    "type": source,
                    "slots": " ".join(map(str, cited_ranks)),
                    "both": " ".join(map(str, joint)),
                    "direct_both": int(d["new_direct"])
                    and int(int(d["new_slot"]) in joint),
                    "locations": " | ".join(added),
                }
            )
        for item in plan:
            cited = set(item["pair_ranks"])
            both = sorted(
                n for n in extra if {f"P{n}.A", f"P{n}.B"} <= set(item["sides"])
            )
            representative = int(d["new_direct"]) and item["rank"] == int(d["new_slot"])
            flags = {
                "cross_pair": len(cited) > 1,
                "changed_pair": bool(cited & changed),
                "complement": bool(cited & extra),
                "both_ends": bool(both),
            }
            for name, flag in flags.items():
                totals[name] += flag
                totals["direct_" + name] += int(representative and flag)
                totals["gained_" + name] += int(
                    representative and d["change"] == "1" and flag
                )
            records.append(
                {
                    "case": sid,
                    "slot": item["rank"],
                    "change": d["change"],
                    "representative": int(representative),
                    "sides": " ".join(item["sides"]),
                    "changed": " ".join(map(str, sorted(cited & changed))),
                    "complement": " ".join(map(str, sorted(cited & extra))),
                    "both_ends": " ".join(map(str, both)),
                }
            )
    out.mkdir(parents=True)
    save(out / "slots.tsv", records)
    save(out / "locations.tsv", pairs)
    write_json(out / "summary.json", totals)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for name in ("base", "new", "replay", "out"):
        cli.add_argument(name, type=Path)
    args = cli.parse_args()
    measure(args.base, args.new, args.replay, args.out)
