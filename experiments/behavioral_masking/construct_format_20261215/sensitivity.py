"""Descriptive checks, keeping repeated probes within the same delivery."""

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from report import ARMS, DOC, read_rows, save

from eviweave.artifacts import write_json


def analyze(report, out):
    rows = read_rows(report / "probes.tsv")
    edits = {
        (x["case"], x["repeat"], x["mask"])
        for x in read_rows(DOC / "implementation_edits.tsv")
    }
    cells = defaultdict(dict)
    for r in rows:
        r["edits_tested_source"] = int((r["case"], r["repeat"], r["mask"]) in edits)
        cells[r["case"], r["arm"]][r["repeat"]] = r
    counts = []
    for label, excluded in {
        "all": set(),
        "without_existing": {"S041"},
        "without_Koota": {"S041", "S042", "S043"},
    }.items():
        for arm in ARMS:
            part = [r for r in rows if r["arm"] == arm and r["case"] not in excluded]
            totals = Counter(r["case"] for r in part if r["hit"] == "1")
            counts.append(
                {
                    "set": label,
                    "arm": arm,
                    "n": len(part),
                    **{
                        k: sum(int(r[k]) for r in part)
                        for k in (
                            "hit",
                            "clean_hit",
                            "design",
                            "paired",
                            "variant_only",
                            "raw",
                            "raw_miss",
                        )
                    },
                    "unaltered_pair": sum(
                        r["clean_hit"] == r["paired"] == "1"
                        and not r["edits_tested_source"]
                        for r in part
                    ),
                    "comparable_pair": sum(
                        r["clean_hit"] == r["paired"] == r["comparable"] == "1"
                        and not r["edits_tested_source"]
                        for r in part
                    ),
                    "paired_hit": sum(r["hit"] == r["paired"] == "1" for r in part),
                    "strict_pair": sum(
                        r["paired"] == r["clean_hit"] == "1" for r in part
                    ),
                    "both": sum(n == 2 for n in totals.values()),
                    "once": sum(n == 1 for n in totals.values()),
                    "reasoning": round(mean(int(r["reasoning"]) for r in part), 1),
                }
            )
    cases = []
    flags = []
    for sid in sorted({r["case"] for r in rows}):
        line = {"case": sid}
        for arm in ARMS:
            rep = cells[sid, arm]
            assert set(rep) == {"1", "2"}
            line[arm + "_hit"] = "".join(rep[i]["hit"] for i in ("1", "2"))
            line[arm + "_design"] = "".join(rep[i]["design"] for i in ("1", "2"))
            line[arm + "_reason"] = mean(int(r["reasoning"]) for r in rep.values())
            line[arm + "_same"] = int(
                rep["1"]["code_sha256"] == rep["2"]["code_sha256"] != ""
            )
            for r in rep.values():
                if (
                    r["edits_tested_source"]
                    or r["raw_miss"] == "1"
                    or r["hit"] == "1"
                    and (r["clean_hit"] == "0" or r["paired"] == "0")
                ):
                    flags.append(r)
        cases.append(line)
    comparisons = {}
    for a, b in [
        ("pair", "card"),
        ("pair", "prose"),
        ("prose", "card"),
        ("card", "delta"),
        ("card", "local"),
    ]:
        comparisons[a + "_" + b] = {
            "more_hits": [
                x["case"]
                for x in cases
                if x[b + "_hit"].count("1") > x[a + "_hit"].count("1")
            ],
            "fewer_hits": [
                x["case"]
                for x in cases
                if x[b + "_hit"].count("1") < x[a + "_hit"].count("1")
            ],
            "fewer_reasoning": [
                x["case"] for x in cases if x[b + "_reason"] < x[a + "_reason"]
            ],
            "both_repeats_fewer": [
                x["case"]
                for x in cases
                if all(
                    int(cells[x["case"], b][i]["reasoning"])
                    < int(cells[x["case"], a][i]["reasoning"])
                    for i in ("1", "2")
                )
            ],
        }
    out.mkdir()
    save(out / "counts.tsv", counts)
    save(out / "cases.tsv", cases)
    save(out / "flags.tsv", flags)
    write_json(out / "comparisons.json", comparisons)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("report", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    analyze(a.report, a.out)
