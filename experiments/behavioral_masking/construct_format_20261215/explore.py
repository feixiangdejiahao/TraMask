"""Portable comparison of instructions, process reviews, code, and replay results."""

import argparse
import json
from pathlib import Path

from report import BASE, DOC, ROOT, read_rows, save

from eviweave.artifacts import read_json


def build(report, out):
    notes = [
        row
        for path in sorted((DOC / "process").glob("*.tsv"))
        for row in read_rows(path)
    ]
    index = {(r["case"], r["repeat"], r["arm"]): r for r in notes}
    assert len(index) == len(notes)
    data = read_json(report / "summary.json")
    sources = read_rows(ROOT / f"{BASE}origins_r01" / "origins.tsv")
    cases = {s["case"]: {"source": s, "items": []} for s in sources}
    flat = []
    for row in read_rows(report / "probes.tsv"):
        case, i, arm = row["case"], row["repeat"], row["arm"]
        note = index.pop((case, i, arm))
        for key in ("choice", "reasoning"):
            assert note[key].strip()
        row.update(choice=note["choice"], process=note["reasoning"])
        flat.append(dict(row))
        group = cases[case]
        folder = ROOT / f"{BASE}gen_r0{i}" / "requests" / case / arm
        request = read_json(folder / "request.json")
        if i == "2":
            assert request == read_json(
                ROOT / f"{BASE}gen_r01" / "requests" / case / arm / "request.json"
            )
        txt = request["messages"][1]["content"]
        if arm == "pair":
            group["evidence"] = txt
            group["task"] = row["task"]
        row["hint"] = txt.partition("\n\nSTATIC MATCH\n")[2]
        if row["wrapped"] == "1":
            result = read_json(ROOT / f"{BASE}exec_r0{i}" / "blind" / f"{case}.json")[
                row["mask"]
            ]
            row["code"] = (
                result["program"]["imports"] + "\n" + result["program"]["body"]
            )
            row["observations"] = {k: result[k] for k in ("D0", "D", "R")}
        else:
            row["code"] = row["reason"]
            row["observations"] = {}
        group["items"].append(row)
    assert not index
    data.update(panels=cases)
    template = Path(__file__).with_suffix(".html").read_text()
    html = template.replace(
        "/*RECORDS*/", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    )
    out.mkdir()
    save(out / "reviewed.tsv", flat)
    (out / "index.html").write_text(html)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("report", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    build(a.report, a.out)
