"""Create a self-contained matrix of the reviewed experiments with local evidence links."""

import argparse
import json
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_grounded_20261214.diagnosis import (
    read_table,
    run,
)
from research.v6_host_graft_20261206.case_inputs import ROOT

STUDY = ROOT / "research/construct_grounded_20261214"


def snapshot():
    cases = {
        r["case"]: dict(r, trials=[]) for r in read_table(STUDY / "conditions.tsv")
    }
    extra = {r["case"]: r for r in read_table(STUDY / "row_sources.tsv")}
    for n in range(1, 18):
        path = run(n)
        score = path / ("score_corrected" if n == 16 else "score")
        checks = {r["case"]: r for r in read_table(path / "verification/cases.tsv")}
        reviews = read_table(score / "evidence.tsv")
        if sorted(cases) != sorted(r["case"] for r in reviews):
            raise ValueError(path)
        for row in reviews:
            sid = row["case"]
            slot = row["slot_rank"]
            case = path / "plan/cases" / sid
            files = {
                "原始失败": path.parent
                / "20261109_combination_alternatives_n88_r01/cases"
                / sid
                / "evaluation_failures.json",
                "上游配对": case / "evidence.json",
                "决策回答": case / "decisions/response.json",
                "规划请求": case / "design/request.json",
                "规划回答": case / "design/response.json",
                "补充请求": case / "challenge/request.json",
                "补充回答": case / "challenge/response.json",
                "最终计划": case / "selection.json",
                "冻结程序": path / "gen/cases" / sid / "frozen.json",
                "全题回放": path / "eval/cases" / sid / "observations.json",
            }
            if slot:
                author = (
                    path
                    / f"gen/cases/{sid}/agentic_construct/exec/slot_{int(slot):02}/agent"
                )
                for i, response in enumerate(
                    sorted(author.glob("turn_*_response.json")), 1
                ):
                    files[f"作者请求 {i}"] = response.with_name(
                        response.name.replace("_response", "_request")
                    )
                    files[f"作者回答 {i}"] = response
                files["代表回放"] = ROOT / row["receipt"]
            controls = (
                path.parent
                / "20261214_construct_grounded_controls_r01"
                / sid
                / "observations.json"
            )
            if controls.exists():
                files["独立人工对照"] = controls
            item = {
                k: row[k]
                for k in (
                    "judgment",
                    "mechanism",
                    "evidence",
                    "comparison",
                    "reference_note",
                    "slot_rank",
                )
            }
            stat = checks[sid]
            if slot:
                selected = read_json(case / "selection.json")[int(slot) - 1]
                item["pairs"] = selected["pair_ranks"]
                item["plan"] = (
                    selected["contrast"]
                    + "\n"
                    + selected["change"]
                    + "\n"
                    + selected["read"]
                )
            if n == 16 and sid in extra:
                item["source"] = extra[sid]["source"]
            item.update(
                attempts=stat["attempts"],
                admitted=stat["admitted"],
                links={
                    label: "../../" + str(file.relative_to(ROOT))
                    for label, file in files.items()
                    if file.is_file()
                },
            )
            cases[sid]["trials"].append(item)
    return list(cases.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    template = Path(__file__).with_name("reader.html").read_text()
    data = json.dumps(snapshot(), ensure_ascii=False, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    with args.out.open("x") as stream:
        stream.write(template.replace("/* DATA */", data))
