"""Disentangle within-snippet context cells from candidate cross-snippet evidence."""

import argparse
import re
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.static_variations import variations
from eviweave.validation_use import context_differences
from experiments.behavioral_masking.construct_contrast_20261213.hints import block
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import sources


def inspect(run):
    for folder in sorted((run / "plan/cases").iterdir()):
        sid = folder.name
        e = read_json(folder / "evidence.json")
        text = read_json(folder / "trace/request.json")["messages"][1]["content"]
        if e["hints"] and block(e["hints"]) not in text:
            raise ValueError(f"{sid} different hint text")
        for p, doc, choice, supports, matches in sources(sid, e["pairs"]):
            hints = e["hints"].get(str(p), [])
            if "input_scope" not in doc and hints != variations(
                doc["code_connections"], supports, matches
            ):
                raise ValueError(f"{sid} P{p} cannot reproduce hints")
            ops = {d["operation"] for d in context_differences(supports)}
            profiles = {side: Counter() for side in "AB"}
            for support in supports:
                for side in "AB":
                    for src in support["source_profiles"]:
                        if src["program"] == choice[side]:
                            profiles[side] |= Counter(row["api"] for row in src["rows"])
            # Count one operation name once per P. Require it to be visible in the
            # actual description, not just part of an unrendered ranking cell.
            shown = {
                op
                for op in ops
                if any(
                    h.startswith((op + " differs in ", op + " near ")) for h in hints
                )
            }
            only = {
                op for op in shown if profiles["A"][op] >= 2 and not profiles["B"][op]
            }
            # The stored profiles exclude unrooted uses. For stronger evidence also
            # require the lexical call name to be absent from the full B program.
            literal = {
                op
                for op in only
                if re.fullmatch(r"[A-Za-z_]+\w*", op)
                and not re.search(rf"\b{op}\b", doc["B"]["text"])
            }
            both = {op for op in shown if profiles["A"][op] and profiles["B"][op]}
            yield {
                "case": sid,
                "p": p,
                "hints": len(hints),
                "context_ops": len(ops),
                "shown": len(shown),
                "a_multi_no_b": len(only),
                "absent_in_b_text": len(literal),
                "both_profiles": len(both),
                "a_names": " ".join(sorted(only)),
                "absent_names": " ".join(sorted(literal)),
                "both_names": " ".join(sorted(both)),
                "any_excerpt": int(any(len(doc[k]["text"]) > 2600 for k in "AB")),
            }


def summary(rows):
    keys = (
        "hints",
        "context_ops",
        "shown",
        "a_multi_no_b",
        "absent_in_b_text",
        "both_profiles",
        "any_excerpt",
    )
    return {
        key: {
            "occurrences": sum(r[key] for r in rows),
            "pairs": sum(bool(r[key]) for r in rows),
            "cases": len({r["case"] for r in rows if r[key]}),
        }
        for key in keys
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    rows = list(inspect(args.run))
    args.out.mkdir(parents=True)
    table(args.out / "origin.tsv", rows)
    write_json(args.out / "summary.json", summary(rows))
    print(summary(rows))
