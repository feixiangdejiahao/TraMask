"""Compare identical case/round slots across the original prose, card and new arms."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.relation_probe import SYSTEM
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import HISTORY


def verdict(values, before, after):
    return {
        ("1", "1"): "both",
        ("1", "0"): "loss",
        ("0", "1"): "gain",
        ("0", "0"): "neither",
    }[values[before]["hit"], values[after]["hit"]]


def main(evaluation, panel, out):
    packets = read_json(panel / "inputs.json")["cases"]
    old = read_rows(HISTORY)
    current = read_rows(evaluation / "results.tsv")
    trials = {(v["case"], int(v["repeat"]), v["arm"]): v for v in old + current}
    groups = ("pair", "prose", "card", "A", "B", "C", "D", "E")
    comparisons = []
    for sid, item in packets.items():
        for rep in (1, 2):
            values = {k: trials[sid, rep, k] for k in groups}
            for arm in ("prose", "card"):
                path = (
                    ROOT
                    / f"20261215_construct_format_gen_r0{rep}"
                    / "requests"
                    / sid
                    / arm
                )
                req = read_json(path / "request.json")
                assert req["messages"][0]["content"] == SYSTEM
                assert req["messages"][1]["content"].startswith(
                    item["texts"]["A"] + "\n\nSTATIC MATCH\n"
                )
                assert (
                    req["model"] == "huawei/deepseek-v4.1-flash-1017"
                    and "reasoning_effort" not in req
                )
                assert req["temperature"] == 0

            comparisons.append(
                {
                    "case": sid,
                    "repeat": rep,
                    "automatic_relation": int(bool(item["automatic"])),
                    "prose_to_D": verdict(values, "prose", "D"),
                    "card_to_D": verdict(values, "card", "D"),
                    "card_to_E": verdict(values, "card", "E"),
                    **{
                        f"{k}_{field}": int(v[field])
                        for k, v in values.items()
                        for field in (
                            "hit",
                            "separates",
                            "paired",
                            "prompt",
                            "reasoning",
                            "total",
                        )
                    },
                    "old_choice": values["prose"]["choice"],
                    "old_outcome": values["prose"]["note"],
                    "new_outcome": values["D"]["note"],
                    "manual_outcome": values["E"]["note"],
                }
            )
    cohorts = {
        "all": comparisons,
        "without_S041_S045": [
            r for r in comparisons if r["case"] not in {"S041", "S045"}
        ],
    }
    for key in ("loss", "gain", "both", "neither"):
        cohorts[key] = [r for r in comparisons if r["prose_to_D"] == key]
    totals = {}
    for name, rows in cohorts.items():
        totals[name] = {
            "n": len(rows),
            "has_guidance": sum(r["automatic_relation"] for r in rows),
            "card_to_D": Counter(r["card_to_D"] for r in rows),
            "card_to_E": Counter(r["card_to_E"] for r in rows),
            "results": {
                k: {
                    field: sum(r[k + "_" + field] for r in rows)
                    for field in (
                        "hit",
                        "separates",
                        "paired",
                        "prompt",
                        "reasoning",
                        "total",
                    )
                }
                for k in groups
            },
        }
    out.mkdir()
    save(out / "matched.tsv", comparisons)
    write_json(out / "summary.json", totals)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
