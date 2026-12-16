"""Check frozen A/B inputs, planning work and diversity of selected sources."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json
from eviweave.usage_projection import project_uses
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_upstream_20261213.audit import (
    RESULTS_BM,
    RUNS,
)


def inspect():
    base = RESULTS_BM / RUNS["contrast2"] / "plan/cases"
    for label in ("r13", "baseline", "guided", "contrast1", "contrast2"):
        name = (
            "20261212_construct_transfer_real_n37_r13"
            if label == "r13"
            else RUNS[label]
        )
        root = RESULTS_BM / name
        counts = Counter()
        for d in sorted(base.iterdir()):
            f = root / "plan/cases" / d.name
            a, b = [read_json(p / "evidence.json") for p in (f, d)]
            counts["pairs"] += len(a["pairs"])
            counts["same_pairs"] += a["pairs"] == b["pairs"]
            counts["same_checks"] += a["checks"] == b["checks"]
            if label == "contrast2":
                rendered = redact(project_uses(a["pairs"], {}))
                if (
                    rendered
                    not in read_json(f / "trace/request.json")["messages"][1]["content"]
                ):
                    raise ValueError(f"{d.name}: A/B projection not in Trace")
            if label not in ("baseline", "contrast1", "contrast2"):
                continue
            for slot in read_json(f / "selection.json"):
                if "invalid" in slot:
                    continue
                views = set()
                for row in slot["basis"]:
                    if label != "baseline":
                        views.add(row["view"])
                    elif row["use"].startswith("Implementation: "):
                        views.add("decisions")
                    elif row["use"].startswith("Caller: "):
                        views.add("factors")
                    else:
                        views.add("trace")
                counts["slots"] += 1
                counts["citations"] += len(slot["basis"])
                counts["multi"] += len(views) >= 2
                counts["three"] += len(views) == 3
        row = {
            "version": label,
            "same_pairs": counts["same_pairs"],
            "pairs": counts["pairs"],
            "same_checks": counts["same_checks"],
        }
        if label in ("baseline", "contrast1", "contrast2"):
            for k in ("slots", "citations", "multi", "three"):
                row[k] = counts[k]
            for stage in read_rows(root / "report/stages.tsv"):
                row[stage["stage"] + "_reasoning"] = stage["reasoning_tokens"]
        yield row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(inspect())
    args.out.mkdir(parents=True)
    table(args.out / "versions.tsv", sorted(rows, key=len, reverse=True))
