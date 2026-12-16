"""Unmask the preplanned author comparison after independent review."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.blind import (
    anonymous,
    identity,
)

HISTORY = ROOT / "20261215_construct_format_view_r01/reviewed.tsv"
COUNTS = (
    "answered",
    "wrapped",
    "runnable",
    "named",
    "raw",
    "paired",
    "hit",
    "other",
    "any_hit",
    "separates",
)
COST = ("prompt", "cached", "reasoning", "total", "seconds")


def measured(row, folder, label):
    sid, name = row["sid"], identity(row)
    loc = folder / "requests" / sid / name
    trial = read_json(loc / "trial.json")
    http = read_json(loc / "http.json")
    assert label["case"] == sid
    goal, other = int(label["target"]), int(label["other"])
    # The new automatic instruction for S014 checks failure 8 (retry window).
    # The original fixed pair targets failure 7 (completed signal).
    if row["arms"] in (["N"], ["F"]) and sid == "S014":
        goal, other = other, goal
    info = {
        "status": http["status"],
        "seconds": http["seconds"],
        "answered": 0,
        "prompt": 0,
        "cached": 0,
        "reasoning": 0,
        "total": 0,
        "hit": goal,
        "other": other,
        "any_hit": int(bool(goal or other)),
        "paired": int(label["paired"]),
        "separates": int(label["separates"]),
        "wrapped": int(trial["ok"]),
        "named": 0,
        "runnable": 0,
        "raw": 0,
        "note": label["note"],
    }
    if (loc / "usage.json").is_file():
        usage = read_json(loc / "usage.json")["usage"]
        info.update(
            answered=1,
            prompt=usage["prompt_tokens"],
            cached=usage["prompt_tokens_details"]["cached_tokens"],
            reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
            total=usage["total_tokens"],
        )
    if trial["ok"]:
        (obs,) = read_rows(loc / "run/summary.tsv")
        assert (obs["case"], obs["arm"]) == (sid, name)
        info.update(
            runnable=int(obs["runnable"] == "True"),
            named=int(obs["named"] == "True"),
            raw=int(obs["raw_diff"] == "True"),
        )
    else:
        assert not info["any_hit"]
    return info


def collect(folder, review):
    plan = read_json(folder / "plan.json")
    check = read_json(folder / "completed.json")
    previous = {(r["case"], int(r["repeat"]), r["arm"]): r for r in read_rows(HISTORY)}
    labels = read_rows(review / "labels.tsv")
    new = {r["id"]: r for r in labels}
    assert len(labels) == len(new) == check["requested"]
    rows = []
    for r in plan:
        sid, rep, old = r["sid"], r["rep"], r["history"]
        if old:
            h = previous[sid, rep, old]
            info = {k: int(h[k]) for k in COUNTS + COST[:-1]}
            info.update(note=h["note"], seconds=float(h["seconds"]), status="history")
        else:
            info = measured(r, folder, new.pop(anonymous(r)))
        for arm in r["arms"]:
            rows.append(
                dict(
                    case=sid,
                    repeat=rep,
                    arm=arm,
                    rank=r["rank"] if arm in {"N", "F"} else "",
                    request=identity(r),
                    history=old or "",
                    mask="" if old else anonymous(r),
                    status=info["status"],
                    **{k: info[k] for k in COUNTS + COST},
                    note=info["note"],
                )
            )
    assert not new
    keys = {(r["case"], r["arm"], r["repeat"]) for r in rows}
    assert len(keys) == len(rows)
    return sorted(rows, key=lambda r: (r["case"], r["arm"], r["repeat"]))


def summary(rows):
    sums = {k: sum(r[k] for r in rows) for k in COUNTS + COST}
    sums["seconds"] = round(sums["seconds"], 3)
    hits = Counter(r["case"] for r in rows if r["hit"])
    return dict(
        n=len(rows),
        reused=sum(bool(r["history"]) for r in rows),
        cases_with_hit=len(hits),
        both_repeats=sum(n == 2 for n in hits.values()),
        **sums,
    )


def compare(rows, a, b):
    def trials(arm):
        return {(r["case"], r["repeat"]): r for r in rows if r["arm"] == arm}

    x, y = trials(a), trials(b)
    assert x.keys() == y.keys()
    diff = [k for k in x if x[k]["request"] != y[k]["request"]]
    return {
        "changed": len(diff),
        "old": sum(x[k]["hit"] for k in diff),
        "new": sum(y[k]["hit"] for k in diff),
        "gained": [k for k in diff if x[k]["hit"] < y[k]["hit"]],
        "lost": [k for k in diff if x[k]["hit"] > y[k]["hit"]],
    }


def publish(rows, out):
    groups = sorted({r["arm"] for r in rows})
    arms = {arm: summary([r for r in rows if r["arm"] == arm]) for arm in groups}
    unique = {(r["case"], r["request"]): r for r in rows if not r["history"]}
    results = {
        "arms": arms,
        "contrasts": {
            a + b: compare(rows, a, b)
            for a, b in ("AB", "BC", "CD", "AD", "DE")
            if a in groups and b in groups
        },
        "nonhistorical_requests": summary(list(unique.values())),
        "http": Counter(r["status"] for r in unique.values()),
    }
    out.mkdir()
    save(out / "results.tsv", rows)
    write_json(out / "summary.json", results)


def main(folder, review, out, *scope):
    rows = collect(folder, review)
    if scope:
        from experiments.behavioral_masking.ecgc_guidance_20261215.scope import (
            SUCCESSOR,
        )

        updates = collect(*scope)
        selected = {(r["case"], r["arm"], r["repeat"]): r for r in updates}
        for i, r in enumerate(rows):
            key = r["case"], SUCCESSOR.get(r["arm"]), r["repeat"]
            if key in selected:
                rows[i] = dict(selected.pop(key), arm=r["arm"])
        assert not selected
    publish(rows, out)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
