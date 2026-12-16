"""Separate no-offer treatment with submitted production code. Freeze before authors."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.pair_guidance import SOURCE_COMPLETION, with_changes
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def main(panel, replay, out):
    raw = read_json(panel / "inputs.json")
    out.mkdir()
    cases = {}
    for sid, case in raw["cases"].items():
        if case["offer"]:
            continue
        uses = read_json(replay / sid / "uses.json")
        text = redact(with_changes(case["text"], uses))
        cases[sid] = dict(case, text=text)
        print(sid, len(text))
    write_json(
        out / "inputs.json",
        {"cases": cases, "writer": raw["writer"], "system": SOURCE_COMPLETION},
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
