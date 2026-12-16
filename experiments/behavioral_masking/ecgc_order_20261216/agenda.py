"""Prepare one explicit list of outstanding positions. Never submit a request here."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from experiments.behavioral_masking.ecgc_completion_20261215.author import schedule
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    ROOT,
    WRITERS,
    identity,
    location,
    missing,
    old,
    panel,
)

PREFIX = ROOT / "20261216_ecgc_order"


def new(group):
    return PREFIX.with_name(PREFIX.name + "_" + group)


def assigned(waves):
    scheduled = {}
    for wave in waves:
        for job in read(wave / "batch.json"):
            k = location(Path(), job)
            if k in scheduled:
                prev = scheduled[k][1]
                assert read(prev / "http.json")["status"] == 429
                assert read(prev / "request.json") == read(job["request"])
            scheduled[k] = (job, location(wave, job))
    return scheduled


def decide(scheduled):
    for group, authors in (("plan", "semantic"), ("contract", "supplement")):
        votes = dict(read(old(group) / "choices.json"))
        for sid in list(votes):
            k = Path(group) / "requests" / sid
            if k in scheduled:
                d = scheduled[k][1]
                if (d / "decision.json").exists():
                    votes[sid] = read(d / "decision.json")
        rows, skipped, shared = schedule(panel(group), votes)
        if authors == "supplement":
            for r in rows:
                r["arms"] = ["X"]
        yield group, authors, votes, rows, skipped, shared


def extras(scheduled, out):
    for _, authors, _, rows, _, _ in decide(scheduled):
        frozen = read(old(authors) / "plan.json")
        base = {(r["sid"], identity(r)): r for r in frozen}
        template = read(
            old(authors)
            / "requests"
            / frozen[0]["sid"]
            / identity(frozen[0])
            / "request.json"
        )
        for row in rows:
            sid = row["sid"]
            if (sid, identity(row)) in base:
                assert base[sid, identity(row)] == row
                continue
            d = Path(authors) / "requests" / sid / identity(row)
            if d in scheduled:
                continue
            request = out / d / "request.json"
            template["messages"][1]["content"] = row["text"]
            save(request, template)
            yield {"group": authors, "sid": sid, "row": row, "request": str(request)}


def author_groups():
    for group in WRITERS:
        yield group, old(group)
    for group in ("bind_author", "order_author"):
        d = new(group + "_r01")
        if (d / "plan.json").exists():
            yield group, d


def main(out, *waves):
    out.mkdir()
    scheduled = assigned(waves)
    assert all(location(Path(), j) in scheduled for j in missing())
    pending = []
    for job, d in scheduled.values():
        if (d / "http.json").exists() and read(d / "http.json")["status"] == 429:
            pending.append(job)
    for group, d in author_groups():
        if group in WRITERS:
            continue
        for row in read(d / "plan.json"):
            sid = row["sid"]
            rel = Path("requests") / sid / identity(row)
            http = d / rel / "http.json"
            if (
                group / rel not in scheduled
                and http.exists()
                and read(http)["status"] == 429
            ):
                pending.append(
                    {
                        "group": group,
                        "sid": sid,
                        "row": row,
                        "request": str(d / rel / "request.json"),
                    }
                )
    pending.extend(extras(scheduled, out))
    for job in pending:
        print(location(Path(), job))
    save(out / "pending.json", pending)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
