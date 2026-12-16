"""Freeze the public inputs of one selected Python position. No evaluation data."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import writer_input
from eviweave.path_trace import trace_requirements
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def freeze(panel, output, key, rank):
    path = panel / key
    row = read_json(path / "choices.json")[rank - 1]
    assert 1 <= rank <= 10 and row["rank"] == rank
    system, text = writer_input(
        read_json(path / "uses.json"),
        row,
        "/app/tests/test_ew_probe.py",
        "pytest",
        witness=True,
    )
    output.mkdir()
    write_json(output / key / "question.json", {"system": system, "text": redact(text)})
    write_json(output / key / "requirements.json", trace_requirements(row["path"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("panel", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("key")
    p.add_argument("rank", type=int)
    freeze(**vars(p.parse_args()))
