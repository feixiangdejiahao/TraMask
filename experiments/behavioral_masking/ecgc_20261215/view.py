"""Render a local, offline browser for a scored batch and its separate author audit."""

import argparse
import csv
import json
import os
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def by_sid(path):
    with path.open() as stream:
        return {r["sid"]: r for r in csv.DictReader(stream, delimiter="\t")}


def render(report, confirmations, review, rebuild, out):
    out.mkdir()
    info = read_json(report / "summary.json")
    measured = by_sid(review)
    programs = by_sid(confirmations / "witnesses.tsv")
    content = []
    source = Path(info["source"])
    ranking = Path(info["folder"])

    def link(p):
        return os.path.relpath(p, out)

    for sid, r in by_sid(report / "review.tsv").items():
        row = {k: r[k] for k in ("sid", "grade", "rank", "reason")}
        row["choices"] = []
        if r["count"]:
            choices = ranking / sid / "choices.json"
            row["file"] = link(choices)
            row["choices"] = read_json(choices)
            labels = {
                s[k]
                for s in row["choices"]
                if "invalid" not in s
                for k in ("host", "donor")
            }
            labels.update(s["support"] for s in row["choices"] if "support" in s)
            row["uses"] = {
                u["label"]: {
                    "path": u["path"],
                    "name": u["name"],
                    "code": redact(u["text"]),
                }
                for u in read_json(source / sid / "uses.json")
                if u["label"] in labels
            }
        if r["grade"] == "E":
            trial = programs[sid]
            assert trial["rank"] == r["rank"]
            row["finding"] = measured[sid]["observed"]
            row["stage"] = measured[sid]["stage"]
            row["execution"] = link(trial["observation"])
            request = Path(trial["request"])
            row["input"] = link(request / "input.txt")
            row["author"] = link(request / "program.json")
            if trial.get("project_observation"):
                row["project_observation"] = link(trial["project_observation"])
            elif row["stage"] == "rebuilt":
                row["project_observation"] = link(rebuild / "observation.json")
            if trial.get("executed"):
                row["executed"] = link(trial["executed"])
        content.append(row)

    html = Path(__file__).with_name("sheet.html").read_text()
    html = html.replace("{{record}}", link(review.with_name("README.md")))
    html = html.replace("{{criteria}}", link("research/ecgc_20261215/criteria.md"))
    payload = json.dumps(content, ensure_ascii=False).replace("<", "\\u003c")
    (out / "index.html").write_text(html.replace("/*DATA*/", payload))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("report", "confirmations", "review", "rebuild", "out"):
        p.add_argument(key, type=Path)
    render(**vars(p.parse_args()))
