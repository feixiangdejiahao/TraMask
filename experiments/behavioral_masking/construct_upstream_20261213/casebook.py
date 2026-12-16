"""Render the 37 manual reviews with links to the archived inputs and decisions."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_upstream_20261213.audit import RUNS


def prose(s):
    return (
        s.replace("<", "&lt;")
        .replace("[", "\\[")
        .replace("*", "\\*")
        .replace("_", "\\_")
    )


def render(audit, control):
    base = "../../results/behavioral_masking"
    labels = read_json(control / "protocol.json")["with_hints"]
    paired = {r["case"]: r for r in read_rows(audit / "paired.tsv")}
    pairs = read_rows(audit / "pairs.tsv")
    print("# 37 题的材料、模型取舍与命中对照\n")
    print("[分析报告](README.md) · [审计标准](protocol.md)\n")
    print(
        "P 是原配对，G 表示附加提示定位到关键操作，W 表示线索弱，N 表示无提示。"
        "R 是第二轮三个视角交织后的候选编号。每题末尾 x、y 是本次独立采样的组内序号。"
        "完整候选只要求写清原失败的触发和读数，是否同因命中还要看实际执行。\n"
    )
    for r in read_rows(audit / "cases.tsv"):
        sid = r["case"]
        root = f"{base}/{RUNS['contrast2']}/plan/cases/{sid}"
        old = f"{base}/{RUNS['baseline']}/plan/cases/{sid}"
        target = ", ".join(
            f"P{p['p']}({p['hint']})"
            for p in pairs
            if p["case"] == sid and p["gap"] == "2"
        )
        status = "原评测缺失" if sid == "S044" else "只有一般组合"
        print(f"## {sid} · {target or status}\n")
        print(f"**P{r['best']}**　{prose(r['example'])}\n")
        print(f"**第二轮**　{prose(r['analysis'])}\n")
        if sid != "S044":
            scores = " / ".join(
                "命中" if r[k] == "1" else "未中"
                for k in ("r13", "baseline", "contrast2")
            )
            print(
                f"R13、默认三路、第二轮依次为 {scores}。"
                f"完整候选编号按轨迹、其他视角分别为 {r['trace_r'] or '无'}、{r['other_r'] or '无'}，"
                f"引用其一的名额为 {r['slots'] or '无'}。\n"
            )
        print(
            f"[输入]({root}/trace/request.json) · [轨迹]({root}/trace/response.json) · "
            f"[实现]({root}/decisions/response.json) · [需求]({root}/factors/response.json) · "
            f"[候选]({root}/suggestions.json) · [选题分析]({root}/design/response.json) · "
            f"[名额]({root}/selection.json) · [旧版名额]({old}/selection.json)\n"
        )
        if sid in paired:
            folder = f"{base}/{control.name}/{sid}"
            tags = "，".join(
                f"[{tag}]({folder}/{tag}/response.json) {'有提示' if tag == labels[sid] else '无提示'}"
                for tag in "xy"
            )
            print(f"**配对采样**　{tags}。{prose(paired[sid]['why'])}\n")
        else:
            print("全题没有附加提示，未参加配对采样。\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audit", type=Path)
    parser.add_argument("control", type=Path)
    args = parser.parse_args()
    render(args.audit, args.control)
