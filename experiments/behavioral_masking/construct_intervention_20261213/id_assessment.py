"""Screen for source numbers copied as suggestion indices. No automatic relabeling."""

import argparse
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.transfer import catalog
from experiments.behavioral_masking.construct_intervention_20261213.id_pilot import (
    without_sources,
)
from experiments.behavioral_masking.construct_intervention_20261213.sources import (
    ARMS,
    counts,
    table,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def tokens(s):
    return set(re.findall(r"[a-z_]+|\d+", s.lower()))


def inspect(arm, case, folder):
    rows = read_json(folder / "suggestions.json")
    terms = {i: tokens(r["use"]) for i, r in enumerate(rows, 1)}
    selected = folder / "selection.json"
    if not selected.exists():
        return
    for q in read_json(selected):
        if "invalid" in q:
            continue
        cited = q["row_ids"]
        others = [
            i
            for i, r in enumerate(rows, 1)
            if len(cited) > 1 and i not in cited and cited == r["sources"]
        ]
        words = tokens(" ".join(q[k] for k in ("contrast", "change", "read")))
        scores = {i: len(words & v) / len(words | v) for i, v in terms.items()}
        top = max(scores.values())
        best = [i for i, v in scores.items() if v == top and top > 0]
        yield {
            "arm": arm,
            "case": case,
            "slot": q["rank"],
            "basis": str(cited),
            "matched_rows": str(others),
            "closest": str(best),
            "slots": 1,
            "multiple": int(len(cited) > 1),
            "empty": int(not cited),
            "signal": int(bool(others)),
            "strong": int(len(best) == 1 and best[0] in others),
            "unique": int(len(best) == 1),
            "aligned": int(len(best) == 1 and best[0] in cited),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    arms = (*ARMS, "id_pilot")
    records = []
    for case in read_json(args.batch / "real/plan/plan.json")["cases"]:
        base = args.batch / "real/plan/cases" / case
        alt = args.batch / "id_pilot/plan/cases" / case
        expected = read_json(base / "design/request.json")
        assert without_sources(expected) == len(read_json(base / "suggestions.json"))
        assert expected == read_json(alt / "design/request.json")
        assert (base / "suggestions.json").samefile(alt / "suggestions.json")
        assert (
            redact(catalog(read_json(base / "suggestions.json"), []))
            in expected["messages"][1]["content"]
        )
        for arm in arms:
            records.extend(inspect(arm, case, args.batch / arm / "plan/cases" / case))
    args.out.mkdir(parents=True)
    table(args.out / "slots.tsv", records)
    summary = {a: counts([r for r in records if r["arm"] == a]) for a in arms}
    write_json(args.out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    main()
