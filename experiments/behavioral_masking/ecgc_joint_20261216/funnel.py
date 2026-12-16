"""Join signed-off program verdicts only after checking equality of both pools."""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import save


def combine(materials, archived, current, dev, external, out):
    out.mkdir()
    timings = read_json(current / "summary.json")
    catalog = read_json(materials / "summary.json")
    assert catalog.keys() == timings.keys()
    rows = []
    report = {}
    for split, verdicts, key, ranks in (
        ("dev", dev, "case", "confirmed"),
        ("external", external, "key", "verified"),
    ):
        with (verdicts / "cases.tsv").open() as f:
            decisions = list(csv.DictReader(f, delimiter="\t"))
        for decision in decisions:
            k = decision[key]
            t = timings.pop(k)
            assert t["external"] == (split == "external")
            for name in ("program.json", "choices.json", "uses.json"):
                assert (archived / k / name).read_bytes() == (
                    current / k / name
                ).read_bytes()
            wins = json.loads(decision[ranks])
            assert all(1 <= i <= t["n"] <= 10 for i in wins)
            question = (
                read_json(current / k / "question.json") if t["question"] else None
            )
            appendix = (
                question["text"].partition(
                    "ONLY these fragments are runnable targets: "
                )[2]
                if question
                else ""
            )
            rows.append(
                {
                    "split": split,
                    "key": k,
                    "task": decision.get("task", k),
                    "programs": catalog[k]["programs"],
                    "hosts": catalog[k]["hosts"],
                    "prior": catalog[k]["prior"],
                    "raw": t["candidates"],
                    "unique": t["unique"],
                    "slots": t["n"],
                    "nonempty": int(t["n"] > 0),
                    "overflow": int(t["unique"] > 10),
                    "issues": t["unresolved"],
                    "question": int(bool(question)),
                    "general": int(bool(appendix)),
                    "derived_or_guarded": int(
                        "Possible joins at the SAME call" in appendix
                    ),
                    "guarded": int("branch(" in appendix),
                    "verified": int(bool(wins)),
                    "positions": wins,
                    "primary": int(decision["primary"])
                    if split == "external"
                    else None,
                    "reuse_s": catalog[k]["seconds"],
                    "select_s": t["seconds"],
                }
            )
        subset = [x for x in rows if x["split"] == split]
        totals = Counter()
        for x in subset:
            totals.update({k: v for k, v in x.items() if isinstance(v, (int, float))})
        report[split] = {"size": len(subset), **totals}
        if split == "external":
            report[split].update(
                tasks=len({r["task"] for r in subset}),
                ever_hit=len({r["task"] for r in subset if r["verified"]}),
            )
    assert not timings
    save(out / "cases.tsv", rows)
    write_json(out / "summary.json", report)


if __name__ == "__main__":
    combine(*map(Path, sys.argv[1:]))
