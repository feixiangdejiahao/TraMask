"""Audit the old, undirected archive separately from new directed exports."""

import argparse
import csv
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile
from eviweave.validation_use import context_differences
from experiments.behavioral_masking.construct_context_20261213.replay import replay
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    RESULTS_BM,
    TOP,
    archive,
    sources,
)

LIVE = RESULTS_BM / "20261213_construct_live_r01"
HISTORY = RESULTS_BM / "20261213_history_n37_r01"
BRIDGES = RESULTS_BM / "20261213_top10_combinations_r01/families.tsv"


def inspect_pair(doc, pick, supports, inventory):
    # Old archives contain the changed slots but no directed witnesses. A
    # different expression at a named slot is only a retrieval opportunity.
    receipts = defaultdict(set)
    bindings = set()
    for support in supports:
        for profile in support["source_profiles"]:
            for row in profile["rows"]:
                for span in row["operation_ranges"]:
                    receipts[profile["program"]].add((row["api"], tuple(span)))
                for b in row["target_port_bindings"]:
                    bindings.add((profile["program"], row["api"], str(b["target"])))
    calls = defaultdict(lambda: {"A": [], "B": []})
    flags = set()
    for side in "AB":
        if "declaration" in doc[side]["kind"]:
            continue
        key = pick[side]
        raw = doc[side]["text"].encode()
        site_keys = set()
        for site in inventory[key]["sites"]:
            api, span = site["api"], tuple(site["range"])
            site_keys.add((api, span))
            inputs = defaultdict(list)
            for item in site["inputs"]:
                inputs[item["slot"]].append(raw[slice(*item["range"])].decode())
            calls[api][side].append(((api, span) in receipts[key], dict(inputs)))
        if receipts[key] & site_keys:
            flags.add("site_" + side)
    if bindings:
        flags.add("target_binding")
    differences = context_differences(supports)
    details = []
    for change in differences:
        op = change["operation"]
        a, b = (calls[op][k] for k in "AB")
        if not a or not b or not any(bound for bound, _ in a + b):
            continue
        flags.add("one_anchor")
        if all(any(bound for bound, _ in side) for side in (a, b)):
            flags.add("both_anchors")
        if max(len(a), len(b)) > 1:
            flags.add("repeated")
        varied = []
        for slot in change["varies"]:
            if not (slot.startswith("arg") and slot[3:].isdigit()):
                continue
            values = [
                {tuple(item.get(slot, ())) for _, item in side} for side in (a, b)
            ]
            if len(values[0] | values[1]) == 1:
                continue
            flags.add("argument")
            if () in values[0] | values[1]:
                flags.add("omission")
            if any(len(v) > 1 for v in values):
                flags.add("multivalued")
            varied.append(slot)
        details.append({**change, "textually_distinct_arguments": varied})
    statuses = [[p["status"] for p in inventory[pick[k]]["processes"]] for k in "AB"]
    if any("runner" in side for side in statuses):
        flags.add("zero_exit")
    if all("runner" in side for side in statuses):
        flags.add("two_zero_exits")
    if any(
        s.startswith("runner") or s == "exit unobserved"
        for side in statuses
        for s in side
    ):
        flags.add("process")
    return flags, details


def project(case, out):
    sid = case.name
    pairs = read_json(case / "evidence.json")["pairs"]
    packages = archive(TOP / sid / "portfolio/cases" / sid / "packages.json.gz")
    history = read_json(HISTORY / f"{sid}.json")["processes"]
    inventory, records, flags = {}, {}, []
    programs, profiles = [], []
    issues = set()
    for rank, doc, pick, supports, _ in sources(sid, pairs):
        if "input_scope" in doc:
            records[rank] = {"input_scope": doc["input_scope"]}
            flags.append((sid, rank, {"restricted"}))
            continue
        issues.add(doc["issue"])
        for k, p in zip("AB", packages[pick["complete_identity"]], strict=True):
            assert p["id"] == pick[k]
            if p["id"] not in inventory:
                programs.append(p)
                profiles.append(program_profile(p, collect_material_facts=True))
                inventory[p["id"]] = {
                    **operation_sites(profiles[-1]),
                    "kind": p["kind"],
                    "source": p["source"],
                    "sha256": p["sha256"],
                    "processes": history.get(p["source"], [])
                    if p["kind"] in {"formal_test", "direct_script"}
                    else [],
                }
        present, changes = inspect_pair(doc, pick, supports, inventory)
        records[rank] = {"A": pick["A"], "B": pick["B"], "undirected": changes}
        flags.append((sid, rank, present))
    write_json(out / "cases" / f"{sid}.json", {"programs": inventory, "pairs": records})
    if not programs:
        return flags, [], None
    (issue,) = issues
    rows, data, cost = replay(issue, programs, profiles, records, inventory)
    write_json(out / "directed" / f"{sid}.json", data)
    return flags, [{"case": sid, **r} for r in rows], {"case": sid, **cost}


def evaluate_bridges(out):
    # Only this retrospective check reads manual annotations.
    with BRIDGES.open() as f:
        visible = [
            row for row in csv.DictReader(f, delimiter="\t") if row["scope"] == "节选"
        ]
    rows = []
    for row in visible:
        sid = row["case"]
        record = read_json(out / "cases" / f"{sid}.json")
        ends = row["bridge"].split("+")
        calls, varied = [], []
        for end in ends:
            rank, side = end[1:].split(".")
            pair = record["pairs"][rank]
            piece = record["programs"][pair[side]]
            sites = [] if "declaration" in piece["kind"] else piece["sites"]
            calls.append({c["api"] for c in sites})
            varied.append({d["operation"] for d in pair["undirected"]})
        rows.append(
            {
                "case": sid,
                "family": row["family"],
                "bridge": row["bridge"],
                "sides": "".join(sorted(e[-1] for e in ends)),
                "common_api": int(bool(set.intersection(*calls))),
                "common_contrast": int(bool(set.intersection(*varied, *calls))),
                "one_contrast": int(
                    bool(set.intersection(*calls) & set.union(*varied))
                ),
                "previous_menu": int(bool(row["menu_side"])),
            }
        )
    table(out / "bridges.tsv", rows)
    return {
        "families": len(rows),
        "cases": len({r["case"] for r in rows}),
        "sides": Counter(r["sides"] for r in rows),
        **{
            k: sum(r[k] for r in rows)
            for k in ("common_api", "common_contrast", "one_contrast", "previous_menu")
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=False)
    rows, directed, cost = [], [], []
    for case in sorted((LIVE / "plan/cases").iterdir()):
        flags, replayed, timing = project(case, out)
        rows.extend(flags)
        directed.extend(replayed)
        if timing:
            cost.append(timing)
    table(out / "directed.tsv", directed)
    table(out / "timing.tsv", cost)
    fields = sorted(set.union(*(f for _, _, f in rows)))
    table(
        out / "pairs.tsv",
        [
            {"case": sid, "pair": p, **{k: int(k in f) for k in fields}}
            for sid, p, f in rows
        ],
    )
    summary = {
        k: {
            "pairs": sum(k in f for _, _, f in rows),
            "cases": len({s for s, _, f in rows if k in f}),
        }
        for k in fields
    }
    summary["total"] = {"pairs": len(rows), "cases": len({sid for sid, _, _ in rows})}
    summary["replay"] = {
        "cases": len(cost),
        "selected": len(directed),
        "cross_pairs": sum(r["cross"] > 0 for r in directed),
        "cross_cases": len({r["case"] for r in directed if r["cross"]}),
        **{
            k: sum(r[k] for r in directed)
            for k in directed[0]
            if k not in ("case", "pair")
        },
        **{k: sum(r[k] for r in cost) for k in ("without", "with")},
    }
    summary["bridges"] = evaluate_bridges(out)
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
