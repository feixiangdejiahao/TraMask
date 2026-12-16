"""Compare the reviewed arms and the text budgets actually consumed by their evidence."""

import argparse
import itertools
import re
from collections import Counter
from pathlib import Path
from statistics import median

from eviweave.artifacts import read_json, write_json
from eviweave.grounded_uses import uses
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    ROOT,
    TASKS,
    read,
    rows,
)
from experiments.behavioral_masking.condition_selection_20261214.evaluate import (
    BASE,
    STUDY,
    supported,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from experiments.behavioral_masking.observation_ranking_20261214.frozen import (
    load_grounded_evidence,
)


def costs(evidence):
    programs = {p[k]["id"]: p[k] for p in evidence["pairs"] for k in "AB"}
    body = uses(evidence["pairs"], evidence["relations"])
    return {
        "pairs": len(evidence["pairs"]),
        "fragments": len(programs),
        "bytes": sum(len(p["text"].encode()) for p in programs.values()),
        "uses_bytes": len(body.encode()),
    }, body


def compare(run, assessment, out):
    counts = {r["trial"]: r for r in rows(run / "audit.tsv")}
    panels = {
        r["trial"]: r
        for m in ("deepseek", "glm", "luna")
        for r in rows(STUDY / m / "ablation.tsv")
    }
    assert panels.keys() == counts.keys()
    cases = []
    for r in rows(assessment / "paired.tsv"):
        t = r["trial"]
        folder = Path(counts[t]["model"]) / t
        issue = (TASKS / r["task"] / "instruction.md").read_text()
        original = load_grounded_evidence(BASE / folder, issue)
        result = read(run / folder / "grounded.json.gz")
        before, _ = costs(original)
        after, body = costs(result)
        panel = panels[t]
        data = {
            "trial": t,
            "model": r["model"],
            "group": r["group"],
            "baseline": int(r["baseline"]),
        }
        for arm, version in (("fixed", "12"), ("sessions", "13")):
            choices = read_json(Path(f"{ROOT}_pilot_r{version}") / (t + ".json"))
            refs = panel[arm + "_refs"]
            data[arm] = int(supported(panel[arm]))
            data[arm + "_mode"] = panel[arm]
            data[arm + "_refs"] = refs
            data[arm + "_pairs"] = len(choices)
            assert len(choices) <= 10
            if data[arm]:
                assert refs and all(
                    choices[int(i) - 1][k] for i, k in re.findall(r"P(\d+)([AB])", refs)
                )
        shortened = []
        for i, k in re.findall(r"P(\d+)([AB])", r["new_refs"]):
            if result["pairs"][int(i) - 1][k]["text"] not in body:
                shortened.append("P" + i + k)
        data.update(
            material=int(r["material"]),
            conservative=int(r["conservative"]),
            shortened=",".join(shortened),
            note=panel["note"],
        )
        for name, profile in (("old", before), ("new", after)):
            data.update({f"{name}_{field}": v for field, v in profile.items()})
        cases.append(data)
    out.mkdir()
    save(out / "arms.tsv", cases)
    columns = ("baseline", "fixed", "sessions", "material", "conservative")
    summary = {}
    for name in (
        "all",
        "deepseek",
        "glm",
        "luna",
        "same_task",
        "same_repo",
        "new_repo",
    ):
        sample = [v for v in cases if name in ("all", v["model"], v["group"])]
        summary[name] = {
            "n": len(sample),
            **{k: sum(x[k] for x in sample) for k in columns},
        }
    summary["moves"] = {
        y: dict(Counter(c[y] - c[x] for c in cases))
        for x, y in itertools.pairwise(columns)
    }
    summary["shortened"] = sum(bool(x["shortened"]) for x in cases)
    summary["median"] = {
        f"{k}_{field}": median(v[f"{k}_{field}"] for v in cases)
        for k in ("old", "new")
        for field in before
    }
    summary["totals"] = {
        column: sum(v[column] for v in cases)
        for column in ("old_pairs", "fixed_pairs", "sessions_pairs", "new_pairs")
    }
    print(summary)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("run", type=Path)
    p.add_argument("assessment", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    compare(args.run, args.assessment, args.out)
