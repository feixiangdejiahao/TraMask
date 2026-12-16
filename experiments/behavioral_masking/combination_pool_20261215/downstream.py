"""Recompute downstream contrasts from frozen runs, without calling a model."""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path

ROOT = Path("results/behavioral_masking")
EDGES = ROOT / "20261213_construct_intervention_r01"
AUDIT = ROOT / "20261213_construct_upstream_audit_r01/audit"
RELATION = ROOT / "20261213_relation_sufficiency_analysis_r01"
OUT = ROOT / "20261215_combination_downstream_r01"


def tsv(path):
    with path.open() as file:
        return list(csv.DictReader(file, delimiter="\t"))


def by_case(path):
    return {row["case"]: row for row in tsv(path)}


def load(path):
    return json.loads(path.read_text())


def old_top10():
    # The link-only experiment and hint ablation used the same legacy evidence.
    hints = {(r["case"], int(r["p"])): r for r in tsv(AUDIT / "pairs.tsv")}
    trace = by_case(AUDIT / "paired.tsv")
    judged = by_case(EDGES / "real/score/evidence.tsv")
    rows = []
    for c in tsv(EDGES / "compare/cases.tsv"):
        sid = c["case"]
        case = Path("plan/cases") / sid
        old = load(ROOT / "20261213_construct_contrast_r02" / case / "evidence.json")
        real = EDGES / "real" / case
        ev = load(real / "evidence.json")
        fragments = {f["uid"]: f for f in ev["fragments"]}
        relevant = []
        guided = []
        for pair, edge in zip(old["pairs"], ev["links"], strict=True):
            assert pair["rank"] == edge["rank"]
            for side in ("A", "B"):
                f = fragments[edge[side]]
                assert all(pair[side][k] == f[k] for k in ("path", "text"))
            h = hints.pop((sid, edge["rank"]))
            if h["gap"] == "2":
                relevant.append(edge["rank"])
                if h["hint"] == "G":
                    guided.append(edge["rank"])

        messages = load(real / "uses/request.json")["messages"]
        expected = "\n".join(
            f"[P{e['rank']} | A=U{e['A']} B=U{e['B']}]" for e in ev["links"]
        )
        prefix, rest = messages[-1]["content"].rsplit("SUGGESTED LINKS\n", 1)
        links, request = rest.split("\n\nREQUEST\n", 1)
        assert links == expected
        messages[-1]["content"] = prefix + "SUGGESTED LINKS\n\n\nREQUEST\n" + request
        assert (
            messages
            == load(EDGES / "unpaired" / case / "uses/request.json")["messages"]
        )

        slot, sources = "", []
        if c["real"] == "1":
            slot = int(judged[sid]["slot_rank"])
            item = load(real / "selection.json")[slot - 1]
            assert item["rank"] == slot
            sources = item["source_ids"]
        both = [
            e["rank"]
            for e in ev["links"]
            if e["rank"] in guided and {e["A"], e["B"]} <= set(sources)
        ]
        assert (sid in trace) == (sid != "S062")
        rows.append(
            dict(
                case=sid,
                task=c["task"],
                repo=c["repo"],
                pairs=len(ev["links"]),
                relevant=relevant,
                guided=guided,
                n=len(guided),
                plain=trace[sid]["plain"] if sid in trace else "",
                static=trace[sid]["static"] if sid in trace else "",
                unpaired=c["unpaired"],
                real=c["real"],
                shuffled=c["shuffled"],
                real_hit_slot=slot,
                sources=sources,
                guided_both=both,
            )
        )
    assert not hints
    return rows


def contrasts(rows):
    groups = []
    for a, b in (("unpaired", "real"), ("shuffled", "real"), ("plain", "static")):
        # S044 has no named baseline failure. S062 had no hint intervention.
        eligible = [r for r in rows if r["case"] != "S044" and r[a] != ""]
        for group, lo, hi in (
            ("all", 0, 10),
            ("0", 0, 0),
            ("1", 1, 1),
            ("2+", 2, 10),
            ("1+", 1, 10),
        ):
            sub = [r for r in eligible if lo <= r["n"] <= hi]
            groups.append(
                dict(
                    control=a,
                    treatment=b,
                    guided=group,
                    cases=len(sub),
                    tasks=len({r["task"] for r in sub}),
                    repos=len({r["repo"] for r in sub}),
                    before=sum(int(r[a]) for r in sub),
                    after=sum(int(r[b]) for r in sub),
                    gained=[r["case"] for r in sub if r[b] > r[a]],
                    lost=[r["case"] for r in sub if r[b] < r[a]],
                )
            )
    return groups


def fixed_pairs():
    pairs = {}
    for path in (RELATION / "probes.tsv", RELATION / "edits.tsv"):
        for r in tsv(path):
            if r["mode"] != "coverage":
                # The repeat run restarts at 1. Edit samples are post hoc, indexed for storage.
                index = int(r["repeat"]) + (r["mode"] == "repeat")
                pairs.setdefault((r["case"], r["rank"], index), {})[r["arm"]] = r
    rows = []
    for (sid, rank, rep), arm in pairs.items():
        assert len({r["identity"] for r in arm.values()}) == 1
        row = dict(case=sid, rank=rank, repeat=rep, origin=arm["ab"]["origin"])
        for key in ("ab", "relation", "edit"):
            if key == "edit" and key not in arm:
                row.update(edit_aligned="", edit_moved="", edit_any="")
                continue
            r = arm[key]
            version = {"primary": 1, "repeat": 3, "edit": 4}[r["mode"]]
            root = ROOT / f"20261213_relation_sufficiency_r{version:02}"
            req = load(root / sid / f"P{rank}" / r["repeat"] / key / "request.json")
            if key == "ab":
                baseline = req
            else:
                text, match = req["messages"][-1]["content"].rsplit(
                    "\n\nSTATIC MATCH\n", 1
                )
                req["messages"][-1]["content"] = text
                assert match and req == baseline
            row[key + "_aligned"] = int(r["aligned"])
            row[key + "_moved"] = int(r["moved"] != "-")
            row[key + "_any"] = int(r["any_hit"] != "-")
        rows.append(row)
    return rows


def current():
    scores = by_case(ROOT / "20261215_construct_decline_r04/cases.tsv")
    rows = []
    for r in tsv(ROOT / "20261215_combination_coverage_r01/cases.tsv"):
        c = scores[r["case"]]
        assert c["R03_R04_R05_same_material"] == "1"
        row = dict(case=r["case"], level=r["cross_link"], ranks=r["link_ranks"])
        row.update({v: int(c[v]) for v in ("R03", "R04", "R05")})
        rows.append(row)
    return rows


def collect():
    old = old_top10()
    fixed = fixed_pairs()
    groups = contrasts(old)
    recent = current()
    return {"legacy": old, "contrasts": groups, "matched": fixed, "current": recent}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUT)
    out = parser.parse_args().out
    data = collect()
    out.mkdir()
    for name, rows in data.items():
        with (out / f"{name}.tsv").open("x") as file:
            writer = csv.DictWriter(
                file, fieldnames=rows[0], delimiter="\t", lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
    print(
        Counter(
            (r["ab_aligned"], r["relation_aligned"], r["ab_any"], r["relation_any"])
            for r in data["matched"]
            if r["repeat"] == 1
        )
    )
