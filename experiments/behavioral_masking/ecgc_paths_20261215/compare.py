"""Match complete, independently reviewed instructions *after* selection.

A match is a reusable positive judgment. Absence of a match does not imply
all other proposals were negatives. Never use an execution delta as a grade.
"""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json
from experiments.behavioral_masking.ecgc_20261215.evaluate import table
from experiments.behavioral_masking.ecgc_distinctions_20261215.confirm import by_sid


def locate(witness, choices, *, activation=False):
    for row in choices:
        if "invalid" in row:
            continue
        same_keep = witness["keep"] == row["keep"] or (
            activation and row["keep"].startswith(witness["keep"])
        )
        if same_keep and all(
            witness[k] == row[k]
            for k in ("host", "donor", "control", "variant", "read")
        ):
            return row["rank"]
    return None


def run(a):
    a.out.mkdir()
    grades = by_sid(a.report / "review.tsv")
    manual = by_sid(a.pure_grades)
    former = by_sid(a.history / "acceptance_checked.tsv")
    fixed = Path(read(a.panel / "batch.json")["fixed"])
    three = by_sid(a.history / "activated.tsv")
    old_xmcp = by_sid(a.history / "xmcp_subset.tsv")
    cases = read(a.panel / "sources.json")
    verified = {}
    counts = Counter()
    calls = []
    coverage = []
    for sid, grade in grades.items():
        row = {
            "sid": sid,
            "one": former[sid]["grade"] == "E",
            "three": three[sid]["grade"] == "E",
            "pure": sid in manual and int(manual[sid]["rank"]) > 0,
            "complete": grade["grade"] == "E",
        }
        coverage.append(row)
        if sid not in cases:
            assert not row["complete"]
            continue
        full = read(a.rank / sid / "choices.json")
        pure = read(a.pure / sid / "choices.json")
        cold = read(a.unobserved / sid / "choices.json")
        assert [r["rank"] for r in full] == list(range(1, len(full) + 1)) and len(
            full
        ) <= 10
        counts.update(r["path"]["origin"] if "path" in r else "invalid" for r in full)
        assert bool(pure) == (sid in manual)
        if pure:
            assert len(pure) == int(manual[sid]["count"])
        stats = read(a.rank / sid / "search.json")
        no_trace = read(a.unobserved / sid / "search.json")
        calls.append(
            {
                "sid": sid,
                "requested": stats["needs_contract"],
                "without_execution": no_trace["needs_contract"],
                "raw": stats["raw"],
                "paths": len(stats["program"]),
                "pure": len(pure),
                "slots": len(full),
            }
        )
        if row["complete"]:
            witness = full[int(grade["rank"]) - 1]
            assert witness["path"]["origin"] in ("semantic", "program", "combined")
            verified[sid] = witness
            assert locate(witness, pure) == (
                int(manual[sid]["rank"]) if row["pure"] else None
            )
            # Another reviewed proposal can still cover the case even when the
            # representative is absent. Check it separately, without merging fields.
            row.update(
                rank=witness["rank"],
                origin=witness["path"]["origin"],
                same_without_execution=locate(witness, cold),
            )
            if row["one"]:
                prior = read(fixed / sid / "choices.json")[int(former[sid]["rank"]) - 1]
                row.update(
                    prior_without_execution=locate(prior, cold, activation=True),
                    prior_retained=locate(prior, full, activation=True),
                )
    table(a.out / "ablation.tsv", coverage)
    table(a.out / "budget.tsv", calls)
    partial = []
    for sid, source in read(a.requests).items():
        prev = old_xmcp[sid]
        choices = read(a.xmcp / sid / "choices.json")
        retained = None
        prior = prev["grade"] == "E"
        if prior:
            card = read(Path(source) / sid / "choices.json")[int(prev["rank"]) - 1]
            retained = locate(card, choices, activation=True)
        witness = verified[sid]
        direct = (
            locate(witness, choices) if witness["path"]["origin"] == "program" else None
        )
        partial.append(
            {
                "sid": sid,
                "prior": prior,
                "retained": retained,
                "program": direct,
                "covered": bool(retained or direct),
                "requested": read(a.xmcp / sid / "search.json")["needs_contract"],
            }
        )
    table(a.out / "xmcp.tsv", partial)
    outside = []
    for key, trial in by_sid(a.outside, "key").items():
        d = a.external / key
        draft = read(d / "draft.json")[int(trial["draft_rank"]) - 1]
        choices = read(d / "choices.json")
        rank = locate(draft, choices, activation=True)
        assert rank
        outside.append(
            {
                "key": key,
                "trial": trial["trial"],
                "rank": rank,
                "verdict": trial["judgment"],
                "program": sum(c["path"]["origin"] == "program" for c in choices),
            }
        )
    table(a.out / "outside.tsv", outside)
    summary = {
        "cases": len(grades),
        "origins": counts,
        "representatives": Counter(w["path"]["origin"] for w in verified.values()),
        "coverage": {
            k: sum(v[k] for v in coverage) for k in ("one", "three", "pure", "complete")
        },
        "without_execution_witnesses": sum(
            bool(v.get("same_without_execution") or v.get("prior_without_execution"))
            for v in coverage
        ),
        "budget": {
            k: sum(v[k] for v in calls)
            for k in ("requested", "without_execution", "raw", "paths", "pure", "slots")
        },
        "skip": [r["sid"] for r in calls if not r["requested"]],
        "xmcp": {
            k: sum(bool(v[k]) for v in partial)
            for k in ("prior", "retained", "program", "covered", "requested")
        },
        "outside": Counter(r["verdict"] for r in outside),
    }
    write_json(a.out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in (
        "panel",
        "history",
        "rank",
        "report",
        "pure",
        "pure_grades",
        "unobserved",
        "xmcp",
        "requests",
        "external",
        "outside",
        "out",
    ):
        parser.add_argument(arg, type=Path)
    run(parser.parse_args())
