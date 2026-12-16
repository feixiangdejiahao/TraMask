"""Score the first successful response at every assigned position, retaining invalid choices."""

import sys
from collections import Counter
from pathlib import Path

from eviweave import llm
from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_completion_20261215.report import (
    by_case,
    complete,
    costs,
    paired_evidence,
)
from experiments.behavioral_masking.ecgc_completion_20261215.report import (
    stats as legacy_stats,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.blind import (
    anonymous,
    identity,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import measured
from experiments.behavioral_masking.ecgc_order_20261216.agenda import (
    assigned,
    decide,
    new,
)
from experiments.behavioral_masking.ecgc_order_20261216.packets import mask, trials
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    ROOT,
    WRITERS,
    location,
    missing,
    old,
    panel,
)


def stats(rows):
    counts = legacy_stats(rows)
    counts["complete_contrast"] = sum(
        r["hit"] * r["separates"] * r["paired"] * r["named"] * r["runnable"]
        for r in rows
    )
    return counts


def accounting(folder):
    assert read(folder / "http.json")["status"] == 200, folder
    q = read(folder / "request.json")
    assert q["model"] == llm.XMCP_FLASH and q["temperature"] == 0
    assert "reasoning_effort" not in q and "thinking" not in q
    usage = read(folder / "usage.json")["usage"]
    return Counter(
        sent=1,
        reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
        total=usage["total_tokens"],
    )


def main(out, labels, *waves):
    original = {}
    for key in WRITERS:
        dir_name = ("" if key == "trial" else key + "_") + "blind_review"
        original[key] = {r["id"]: r for r in read_rows(old(dir_name) / "labels.tsv")}
    scheduled = assigned(waves)
    assert all(location(Path(), j) in scheduled for j in missing())
    for job, d in scheduled.values():
        assert read(d / "request.json") == read(job["request"])
    assert read(new("plan_r01") / "requests/S014/request.json") == read(
        new("plan_r02") / "requests/S014/request.json"
    )
    score = read_rows(labels)
    blind = {r["id"]: r for r in score}
    assert len(score) == len(blind)
    out.mkdir()
    spent = Counter()
    runs = []
    physical = []
    for group, row, d, fresh in trials(waves):
        spent += accounting(d)
        sid = row["sid"]
        token = mask(group, row) if fresh else anonymous(row)
        label = blind.pop(token) if fresh else original[group][token]
        info = measured(row, d.parents[2], label)
        arm = {"order_author": "I", "bind_author": "J"}.get(group, row["arms"][0])
        physical.append(
            dict(
                case=sid,
                repeat=row["rep"],
                arm=arm,
                rank=row["rank"],
                request=identity(row),
                history="",
                mask=token,
                **info,
                run=str(d),
            )
        )
        runs.append(d)
    assert not blind and len(runs) == len(set(runs))
    assert sum(not r["mask"] or len(r["mask"]) == 10 for r in physical) == 44
    base = {(r["case"], r["repeat"]): r for r in physical if r["arm"] == "P"}
    assert len(base) == 26
    cases = panel("plan")
    gaps = [s for s, case in cases.items() if not case["offer"]]
    rows = [r for r in physical if r["arm"] not in ("L", "X")]
    semantic = {}
    for group, authors, votes, expected, skipped, shared in decide(scheduled):
        plan = out / group
        tests = out / authors
        for sid, vote in votes.items():
            key = Path(group) / "requests" / sid
            src = (
                scheduled[key][1] if key in scheduled else old(group) / "requests" / sid
            )
            spent += accounting(src)
            assert vote == read(src / "decision.json")
            target = plan / "requests" / sid
            for name in ("usage.json", "http.json", "decision.json"):
                write(target / name, read(src / name))
            write(target / "origin.json", str(src))
        write(plan / "choices.json", votes)
        write(tests / "skipped.json", skipped)
        write(tests / "shared.json", shared)
        arm, policy = ("L", "M") if group == "plan" else ("X", "C")
        semantic[arm] = costs(plan, votes)
        semantic[policy] = costs(plan, gaps)
        materialized = [r for r in physical if r["arm"] == arm]
        prompts = {
            (r["case"], r["request"]): read(Path(r["run"]) / "request.json")[
                "messages"
            ][1]["content"]
            for r in materialized
        }
        assert prompts == {(r["sid"], identity(r)): r["text"] for r in expected}
        full = list(complete(materialized, base, plan, tests, arm))
        rows.extend(full)
        mapped = {(r["case"], r["repeat"]): r for r in full}
        rows.extend(
            dict(mapped[k] if k[0] in gaps else r, arm=policy) for k, r in base.items()
        )
    for folder in (old("lifecycle"), new("plan_r02"), new("bind_r01")):
        spent += accounting(folder / "requests" / "S014")
    previous = {
        (r["case"], int(r["repeat"]), r["arm"]): r
        for f in (
            "20261215_ecgc_guidance_evaluation_r02/results.tsv",
            "20261215_construct_format_view_r01/reviewed.tsv",
        )
        for r in read_rows(ROOT / f)
    }
    by = {
        arm: [r for r in rows if r["arm"] == arm]
        for arm in sorted({r["arm"] for r in rows})
    }
    assert all(len(by[a]) == 26 for a in ("P", "L", "M", "C"))
    assert all(len(by[a]) == 2 for a in ("I", "J"))
    save(out / "physical.tsv", physical)
    save(
        out / "results.tsv",
        sorted(rows, key=lambda r: (r["case"], r["arm"], r["repeat"])),
    )
    save(out / "case.tsv", by_case(base, previous))
    write(
        out / "summary.json",
        {
            "resolved": dict(spent),
            "executed": sum(r["wrapped"] for r in physical),
            "allocated": {a: stats(v) for a, v in by.items()},
            "decisions": semantic,
            "program_offer": {
                label: stats([r for r in by["P"] if (r["case"] in gaps) == gap])
                for label, gap in (("present", False), ("absent", True))
            },
            "novel": {
                a: stats([r for r in v if r["case"] not in ("S041", "S045")])
                for a, v in by.items()
            },
            "matched": {
                a: paired_evidence(by[a], previous) for a in ("P", "L", "M", "C")
            },
        },
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
