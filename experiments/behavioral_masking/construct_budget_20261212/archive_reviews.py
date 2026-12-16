"""Re-express seven fixed Dec 12 score archives for a retrospective audit.

In the old protocol hit IDs were filled in after adjudication. Those IDs are
carried through unchanged. A negative decision can only be attached to its
recorded run retrospectively. Neither step validates the original human labels.
"""

import argparse
import csv
from collections import defaultdict
from pathlib import Path

from eviweave.artifacts import read_json
from experiments.behavioral_masking.construct_budget_20261212 import reviews
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM, ROOT

PORTFOLIOS = ("ranked", "prepared", "lean", "lean_paired")
TRANSFER = {
    "real": "real_n37_r13",
    "shuffled": "shuffled_n37_r10",
    "none": "none_n37_r10",
}


def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def archived(arm):
    if arm in PORTFOLIOS:
        old = RESULTS_BM / f"20261212_construct_{arm}_score_n37_r01"
    else:
        old = RESULTS_BM / f"20261212_construct_transfer_{TRANSFER[arm]}" / "score"
    supplement = ROOT / "research/construct_transfer_20261212/text_only.tsv"
    indirect = {(r["case"], r["rank"]) for r in rows(supplement) if r["arm"] == arm}
    summary = read_json(old / "summary.json")
    run = Path(summary["run"])
    events = defaultdict(list)
    for event in read_json(Path(summary["evaluation"]) / "graded_rows.json"):
        events[event["case"]].append(event)
    result = []
    for record in rows(old / "evidence.tsv"):
        row = {k: record[k] for k in reviews.FIELDS if k != "judgment"}
        sid = record["case"]
        if record["status"] == "hit":
            key = (sid, record["rank"])
            if key in indirect:
                row["judgment"] = "text_only"
                indirect.remove(key)
            else:
                row["judgment"] = "direct"
        else:
            row["judgment"] = record["status"]
            row["evidence_id"] = reviews.portfolio_id(run, sid, events[sid])
            row["receipt"] = str(run / "cases" / sid / "frozen.json")
        result.append(row)
    if indirect:
        raise ValueError(f"unmatched text-only annotation {indirect}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arm", choices=(*PORTFOLIOS, *TRANSFER))
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    reviews.write(args.out, archived(args.arm))
