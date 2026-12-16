"""Freeze the review of an unscored draft. Use rank.py or blind.py on the result."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    REVIEW,
    review_message,
)


def freeze(panel, draft, out):
    out.mkdir()
    sources = read_json(panel / "sources.json")
    write_json(out / "sources.json", sources)
    write_json(out / "batch.json", {"panel": str(panel), "draft": str(draft)})
    for sid in sources:
        source = panel / sid
        target = out / sid
        target.mkdir()
        for name in ("workspace.json", "uses.json"):
            (target / name).hardlink_to(source / name)
        proposed = read_json(draft / sid / "choices.json")
        prompt = read_json(source / "request.json")["prompt"]
        text = review_message(prompt, proposed)
        write_json(target / "request.json", {"system": REVIEW, "prompt": redact(text)})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for field in ("panel", "draft", "out"):
        p.add_argument(field, type=Path)
    freeze(**vars(p.parse_args()))
