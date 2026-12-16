"""Freeze or bind three independent, archive-only Codex reviews. No API receipts are synthesized."""

import argparse
import hashlib
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.path_selection import select
from eviweave.callback_types import CallbackCheck
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def bind(folder):
    key = folder.name
    args, manifest, obs = inputs(key, True)

    def answer(system, text):
        assert (folder / "question.txt").read_text() == system + "\n\n" + text
        return read_json(folder / "parsed.json")

    return select(
        *args,
        observed=obs,
        issues=[],
        callback_check=CallbackCheck(manifest),
        ask=answer,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("panel", type=Path)
    p.add_argument("labels", type=Path)
    p.add_argument("independent", type=Path)
    p.add_argument("--bind-to", type=Path)
    opts = p.parse_args()
    rows = read_rows(opts.labels)
    summary = []
    for model in sorted({v["model"] for v in rows}):
        k = min(
            (v["key"] for v in rows if v["model"] == model and v["final"] == "L"),
            key=lambda x: hashlib.sha256(x.encode()).digest(),
        )
        folder = opts.independent / k
        if opts.bind_to:
            choices = bind(folder)
            assert len(choices) <= 10
            dest = opts.bind_to / k
            dest.mkdir(parents=True)
            write_json(dest / "choices.json", choices)
            summary.append(
                dict(
                    key=k,
                    total=len(choices),
                    valid=sum("invalid" not in c for c in choices),
                )
            )
        else:
            folder.mkdir(parents=True)
            q = read_json(opts.panel / k / "question.json")
            (folder / "question.txt").write_text(q["system"] + "\n\n" + q["text"])
    if opts.bind_to:
        save(opts.bind_to / "counts.tsv", summary)
