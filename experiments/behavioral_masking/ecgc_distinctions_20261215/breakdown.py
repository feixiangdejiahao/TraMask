"""Attribute offline representative cards to their actual upstream source."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_20261215.evaluate import table
from experiments.behavioral_masking.ecgc_distinctions_20261215.confirm import by_sid


def find_match(card, choices, fields):
    return next(
        (r["rank"] for r in choices if all(r.get(k) == card[k] for k in fields)), None
    )


def compare(ranking, pure, official, xmcp, old, manual, receipts, out):
    out.mkdir()
    total = []
    static = {}
    counts = Counter()
    witnesses = Counter()
    for path in sorted(pure.glob("*/choices.json")):
        sid = path.parent.name
        static[sid] = read_json(path)
        choices = read_json(ranking / sid / "choices.json")
        assert static[sid] == [
            r for r in choices if r.get("projection") not in (None, "unmask")
        ]
        counts.update(r.get("projection", "model") for r in choices)
    static_review = by_sid(manual)
    assert {s for s, rows in static.items() if rows} == set(static_review)
    previous = by_sid(old / "activated.tsv")
    first = by_sid(old / "acceptance_checked.tsv")
    grades = by_sid(official / "review.tsv")
    for sid, r in grades.items():
        hit = r["grade"] == "E"
        kind = None
        if hit:
            card = read_json(ranking / sid / "choices.json")[int(r["rank"]) - 1]
            kind = card.get("projection", "model")
            witnesses[kind] += 1
        whole = previous[sid]["grade"] == "E"
        model = first[sid]["grade"] == "E"
        no_calls = static.get(sid, [])
        static_hit = False
        if no_calls:
            checked = static_review[sid]
            assert len(no_calls) == int(checked["count"])
            k = int(checked["rank"])
            static_hit = k > 0
            if static_hit:
                assert hit and card == no_calls[k - 1]
        total.append(
            dict(
                sid=sid,
                three=whole,
                one=model,
                pure_count=len(no_calls),
                pure=static_hit,
                combined=hit,
                mechanism=kind,
                rank=r["rank"],
            )
        )
    table(out / "ablation.tsv", total)
    full = by_sid(old / "xmcp_subset.tsv")
    subset = []
    costs = []
    for sid, folder in sorted(read_json(xmcp / "requests.json").items()):
        grade = full[sid]
        response = read_json(receipts / sid / "response.body")
        bill = response["usage"]
        costs.append(
            dict(
                sid=sid,
                model=response["model"],
                prompt=bill["prompt_tokens"],
                completion=bill["completion_tokens"],
                reasoning=bill["completion_tokens_details"]["reasoning_tokens"],
            )
        )
        before = read_json(Path(folder) / sid / "choices.json")
        after = read_json(xmcp / sid / "choices.json")
        matched = None
        if grade["grade"] == "E":
            candidate = before[int(grade["rank"]) - 1]
            matched = find_match(
                candidate, after, ("host", "donor", "control", "variant", "read")
            )
            assert matched and after[matched - 1]["keep"].startswith(candidate["keep"])
        added = next(
            (
                r["rank"]
                for r in static[sid]
                if r in after
                and grades[sid]["rank"] == str(r["rank"])
                and grades[sid]["grade"] == "E"
            ),
            None,
        )
        subset.append(
            dict(
                sid=sid,
                prior_grade=grade["grade"],
                before=grade["rank"] if matched else None,
                retained=matched,
                static=added,
                combined=bool(matched or added),
            )
        )
    table(out / "xmcp.tsv", subset)
    table(out / "usage.tsv", costs)
    summary = dict(
        slots=counts,
        representatives=witnesses,
        coverage={
            field: sum(row[field] for row in total)
            for field in ("three", "one", "pure", "combined")
        },
        automatic_cases=sum(bool(rows) for rows in static.values()),
        missed_by_skip=[
            r["sid"]
            for r in total
            if r["combined"] and r["pure_count"] and not r["pure"]
        ],
        explicit_gains=[r["sid"] for r in total if r["combined"] and not r["three"]],
        losses=[r["sid"] for r in total if not r["combined"] and r["three"]],
        xmcp_cases=len(subset),
        xmcp_old=sum(bool(r["before"]) for r in subset),
        xmcp_covered=sum(r["combined"] for r in subset),
        xmcp_new=[r["sid"] for r in subset if r["combined"] and not r["before"]],
    )
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in (
        "ranking",
        "pure",
        "official",
        "xmcp",
        "old",
        "manual",
        "receipts",
        "out",
    ):
        p.add_argument(key, type=Path)
    compare(**vars(p.parse_args()))
