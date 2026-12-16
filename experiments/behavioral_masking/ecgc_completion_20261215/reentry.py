"""Exploratory subcohort, chosen by presence of field references before replacement."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.field_lifetimes import REENTRY, reentry_question
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def main(panel, catalog, out):
    raw = read_json(panel / "inputs.json")
    cohort = read_json(catalog / "cohort.json")
    cases = {}
    for sid, rec in raw["cases"].items():
        paths = cohort[sid]["paths"]
        if paths and rec["offer"] is None:
            cases[sid] = dict(rec, text=redact(reentry_question(rec["text"], paths)))
    out.mkdir()
    write_json(
        out / "inputs.json",
        {"writer": raw["writer"], "system": REENTRY, "cases": cases},
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
