"""Check input identity, paired controls and the frozen trial sampling rule."""

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.glm import MODEL, cohort
from experiments.behavioral_masking.ecgc_all_20261215.report import (
    RESEARCH,
    ROOT,
    rows,
    table,
)


def compare(folder):
    panel = read_json(Path(f"{ROOT}_hybrid_r03/batch.json"))["cases"]
    records = []
    for name in ("verify1", "verify2"):
        for row in read_json(Path(f"{ROOT}_{name}_r01/summary.json")):
            key = row["key"]
            if key not in panel:
                continue
            orig = Path(panel[key])
            copy = Path(f"{ROOT}_{name}_r01") / key
            for doc in ("request.json", "pure.json", "workspace.json"):
                assert read_json(orig / doc) == read_json(copy / doc), (key, doc)
            records.append({k: row[k] for k in ("trial", "key", "request_sha256")})
    assert len(records) == len({r["key"] for r in records}) == 96
    table(folder / "python.tsv", records)


def controls(folder):
    grades = [
        r for letter in "abc" for r in rows(RESEARCH / ("control_" + letter + ".tsv"))
    ]
    old = rows(ROOT.parent / "20261215_ew_ablation_r02/xmcp.tsv")
    assert [r["sid"] for r in grades] == [r["sid"] for r in old]
    records = []
    for r, b in zip(grades, old, strict=True):
        sid = r["sid"]
        request = read_json(Path(f"{ROOT}_control_r01") / sid / "request.json")
        former = read_json(
            ROOT.parent / "20261215_ecgc_semantic_r03" / sid / "request.json"
        )
        assert request["messages"] == former["messages"]
        row = {**r, "original": b["prior"], "retained_or_program": b["covered"]}
        for version, field in [("scored", "rank"), ("lexical", "lexical_rank")]:
            key = "hit_" + version
            row[key] = ""
            if r["grade"] == "F":
                assert read_json(Path(f"{ROOT}_control_r01/receipt.json"))[sid] != "ok"
                continue
            c = read_json(Path(f"{ROOT}_control_{version}_r01") / sid / "choices.json")
            if r["grade" if field == "rank" else "lexical_grade"] == "E":
                choice = c[int(r[field]) - 1]
                row[key] = choice["path"]["origin"]
        records.append(row)
    table(folder / "comparison.tsv", records)


def sampling(source, folder):
    index = [
        {k: r[k] for k in ("task_name", "trial_name", "model", "started_at")}
        for r in read_json(source)["rows"]
        if r["model"] == MODEL
    ]
    chosen = cohort(index)
    assert [r["trial_name"] for r in chosen] == [
        r["trial"] for r in read_json(Path(f"{ROOT}_glm_r01/trials.json"))
    ]
    names = {r["trial_name"] for r in chosen}
    table(
        folder / "sampling.tsv",
        [{**r, "chosen": r["trial_name"] in names} for r in index],
    )
    write_json(
        folder / "sampling.json",
        {
            "sha256": sha256(source.read_bytes()).hexdigest(),
            "trials": len(index),
            "selected": len(chosen),
            "per_task": Counter(Counter(r["task_name"] for r in index).values()),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--source", type=Path, default=Path("data/deep-swe/deepswe_v1.1_trials.json")
    )
    a = parser.parse_args()
    a.out.mkdir()
    compare(a.out)
    controls(a.out)
    sampling(a.source, a.out)
