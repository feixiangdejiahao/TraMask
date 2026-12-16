"""Blind model comparison on the identical fixed ranking requests. No adjudication here."""

import argparse
import hashlib
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_20261215.transcript import bind


def prepare(panel, out):
    out.mkdir()
    mapping = {}
    for f in sorted(panel.glob("S*/request.json")):
        request = read_json(f)
        text = request["system"] + "\n\n" + request["prompt"]
        key = hashlib.sha256(text.encode()).hexdigest()[:9]
        d = out / key
        d.mkdir()
        (d / "input.txt").write_text(text)
        mapping[key] = f.parent.name
    write_json(out / "batch.json", {"panel": str(panel), "mapping": mapping})


def collect(source, out):
    config = read_json(source / "batch.json")
    panel = Path(config["panel"])
    out.mkdir()
    report = {}
    for key, sid in config["mapping"].items():
        reply = read_json(source / key / "proposals.json")
        workspace = read_json(panel / sid / "workspace.json")
        choices = bind(workspace, reply)
        report[sid] = {
            "rows": len(choices),
            "invalid": sum("invalid" in r for r in choices),
        }
        (out / sid).mkdir()
        write_json(out / sid / "choices.json", choices)
    write_json(out / "summary.json", {"source": str(source), "cases": report})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("operation", choices=("prepare", "collect"))
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    if a.operation == "prepare":
        prepare(a.source, a.out)
    else:
        collect(a.source, a.out)
