"""Display one frozen experiment's candidates beside an independently assigned target."""

import argparse
import csv
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import (
    ROOT,
)

RESEARCH = Path("research/ecgc_all_20261215")
MODELS = {
    "ds": "deepseek-v4.1-flash-1017",
    "glm": "glm-5-3-flash",
    "luna": "gpt-6-luna",
}


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f, delimiter="\t"))


def targets():
    path = Path(f"{ROOT}_outcomes_r03/targets.tsv")
    return {r["key"]: r for r in rows(path) if r["outcome"] == "fail"}


def view(key, r, panel, rank, fragments, draft):
    print(
        key, r["trial"], r["criterion_status"], r.get("category", ""), r["failed_test"]
    )
    print(
        *(
            r.get(k, "")
            for k in (
                "operation",
                "trigger",
                "observation",
                "keep",
                "change",
                "read",
                "reason",
                "finding",
            )
        )
    )
    if fragments:
        ws = read_json(panel / "workspace.json")
        for u in ws["uses"]:
            if u["label"] in fragments:
                print(u["label"], u["path"], u["name"], u["text"])
        return
    if not (rank / "status.json").exists():
        print("pending")
        return
    status = read_json(rank / "status.json")
    if status["status"] != "ranked":
        print(status)
        return
    for row in read_json(rank / ("draft.json" if draft else "choices.json")):
        if "invalid" in row:
            print(row)
            continue
        print(
            row["rank"],
            row["host"],
            row["donor"],
            *(row[k] for k in ["keep", "control", "variant", "read"]),
            sep=" | ",
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("keys", nargs="*")
    p.add_argument("--fragments", nargs="+")
    p.add_argument("--draft", action="store_true")
    p.add_argument("--list", choices=MODELS)
    p.add_argument(
        "--batches", nargs="+", type=Path, default=[Path(f"{ROOT}_hybrid_r03")]
    )
    args = p.parse_args()
    data = targets()
    index = {}
    for batch in args.batches:
        for key, path in read_json(batch / "batch.json")["cases"].items():
            assert key not in index
            index[key] = Path(path), batch / key
    if args.list:
        for key, r in sorted(data.items()):
            if r["model"] == MODELS[args.list]:
                result = index[key][1] / "status.json" if key in index else None
                print(
                    key,
                    read_json(result)["status"]
                    if result and result.exists()
                    else "pending",
                    r["trial"],
                    r["criterion_status"],
                )
    for k in args.keys:
        (key,) = [j for j in data if j.startswith(k)]
        view(key, data[key], *index[key], args.fragments, args.draft)
