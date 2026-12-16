"""Frozen-output diagnostic. No new prompt, secret, execution or search."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from eviweave.behavior_paths import Uses
from eviweave.operand_paths import _cells
from eviweave.role_alignment import syntax_key
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_diagnosis_20261216.funnel import BASE, STUDY
from experiments.behavioral_masking.ecgc_paths_20261216.domain import ROOT, inputs


def sites(key, labels):
    (ws, pr, s, t, i, _src), _, obs = inputs(key, True)
    idx = Uses(ws, pr, s, t, i, obs, syntax_key=syntax_key)
    return {
        "uses": [
            {
                "label": l,
                "kind": idx.uses[l]["kind"],
                "program": idx.uses[l]["text"],
                "calls": [
                    {
                        "at": at,
                        "call": idx.call(at),
                        "operands": idx.operands(at),
                        "event": idx.events[at],
                    }
                    for at in idx.by_label[l]
                ],
            }
            for l in labels
        ],
        "cells": [
            {"at": c.at, "port": c.port, "content": c.content}
            for c in _cells(idx)
            if c.at[0] in labels
        ],
    }


def main(out):
    out.mkdir()
    history = {
        r["key"]: r
        for r in read_rows(ROOT / "20261215_ecgc_all_report_r01/deliveries.tsv")
    }
    table = []
    for line in read_rows(BASE):
        if line["split"] != "external":
            continue
        key = line["key"]
        program = read(STUDY / key / "choices.json")
        old = history[key]
        use_previous = not program
        folder = Path(old["ranking"]) if use_previous else STUDY / key
        chosen = read(folder / "choices.json")
        assert len(chosen) <= 10
        grade = (
            old["grade"]
            if use_previous
            else "E"
            if line["confirmed"] != "[]"
            else "unconfirmed"
        )
        primary = (
            int(grade == "E" and old["basis"] == "target")
            if use_previous
            else int(line["primary"])
        )
        table.append(
            {
                "key": key,
                "model": old["model"],
                "task": old["task"],
                "origin": "archived" if use_previous else "current",
                "slots": len(chosen),
                "grade": grade,
                "primary": primary,
                "old_blocker": old["blocker"],
                "choices": str(folder / "choices.json"),
            }
        )
        if use_previous and grade == "E":
            witness = chosen[int(old["rank"]) - 1]
            labels = witness["host"], witness["donor"]
            write(
                out / key / "projection.json", dict(old=witness, **sites(key, labels))
            )
    save(out / "assignment.tsv", table)
    old = [r for r in table if r["origin"] == "archived"]
    write(
        out / "summary.json",
        {
            "submissions": len(table),
            "archived": len(old),
            "historic_grades": Counter(r["grade"] for r in old),
            "historic_blockers": Counter(r["old_blocker"] for r in old),
            "by_model": {
                m: sum(r["grade"] == "E" and r["model"] == m for r in table)
                for m in sorted({r["model"] for r in table})
            },
            "any_confirmed": sum(r["grade"] == "E" for r in table),
            "primary": sum(r["primary"] for r in table),
        },
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
