"""Check static hint coverage against upstream targets before examining test outcomes."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.static_variations import variations
from eviweave.validation_use import context_differences
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources


def inspect(run):
    for case in read_json(run / "plan/plan.json")["cases"]:
        evidence = read_json(run / "plan/cases" / case / "evidence.json")
        for rank, doc, _, supports, matches in sources(case, evidence["pairs"]):
            if "input_scope" in doc:
                continue
            prev = evidence["hints"][str(rank)]
            now = variations(doc["code_connections"], supports, matches)
            contexts = context_differences(supports)
            for match in matches:
                contexts.extend(match["relation"].get("context_differences", ()))
            names = [
                d["target"]
                for d in contexts
                if not d["ports"] and d["target"] != d["operation"]
            ]
            row = {
                "case": case,
                "pair": rank,
                "with_named_target": int(bool(names)),
                "target_occurrences": len(names),
                "distinct_targets": len(set(names)),
            }
            for version, hints in (("before", prev), ("after", now)):
                row[version + "_nonempty"] = int(bool(hints))
                row[version + "_hints"] = len(hints)
                row[version + "_chars"] = sum(map(len, hints))
                row[version + "_literal"] = sum(
                    any(name in hint for hint in hints) for name in names
                )
                row[version + "_distinct_literal"] = sum(
                    any(name in hint for hint in hints) for name in set(names)
                )
                row[version] = "\n".join(hints)
            yield row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("contrast", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(inspect(args.contrast))
    counts = Counter(pairs=len(rows))
    for row in rows:
        counts.update({k: v for k, v in row.items() if type(v) is int and k != "pair"})
    args.out.mkdir(parents=True)
    table(args.out / "hints.tsv", rows)
    write_json(args.out / "summary.json", counts)
