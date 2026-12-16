"""Check all rejected HTTP calls against their successful responses and score new arms."""

import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as write
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import measured
from experiments.behavioral_masking.ecgc_order_20261216.agenda import (
    assigned,
    author_groups,
    new,
)
from experiments.behavioral_masking.ecgc_order_20261216.evaluate import (
    accounting,
    stats,
)
from experiments.behavioral_masking.ecgc_order_20261216.packets import mask
from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
    PANELS,
    location,
    old,
)


def requests(waves):
    for group, directory in [
        *((k, old(k)) for k in (*PANELS, "lifecycle")),
        *author_groups(),
    ]:
        for f in sorted((directory / "requests").rglob("http.json")):
            yield group / f.parent.relative_to(directory), f.parent
    for name in ("plan_r01", "plan_r02", "bind_r01"):
        yield Path("extra") / name.split("_")[0] / "S014", new(name) / "requests/S014"
    for wave in waves:
        for j in read(wave / "batch.json"):
            yield location(Path(), j), location(wave, j)


def audit(waves):
    slots = defaultdict(list)
    for key, folder in requests(waves):
        slots[key].append(folder)
    output = []
    for key, attempts in sorted(slots.items()):
        answer = attempts[-1]
        for d in attempts[:-1]:
            assert read(d / "http.json")["status"] == 429, d
            assert read(d / "request.json") == read(answer / "request.json")
        usage = accounting(answer)
        output.append(
            dict(
                key=str(key),
                rejected=len(attempts) - 1,
                prior=" ".join(map(str, attempts[:-1])),
                success=str(answer),
                **usage,
            )
        )
    return output


def main(out, baseline, review, *waves):
    audit_rows = audit(waves)
    current = assigned(waves)
    base = read(baseline / "summary.json")
    labels = read_rows(review)
    blind = {r["id"]: r for r in labels}
    assert len(labels) == len(blind)
    for r in read_rows(baseline / "physical.tsv"):
        if len(r["mask"]) == 12:
            blind.pop(r["mask"])
    authors = []
    votes = []
    spent = Counter(base["resolved"])
    for j, d in current.values():
        if j["group"] not in ("coarse", "coarse_author", "structure_author"):
            continue
        assert read(d / "request.json") == read(j["request"])
        cost = accounting(d)
        spent += cost
        row = j["row"]
        if row is None:
            q = read(d / "request.json")
            assert "\n\nG1\n" not in q["messages"][1]["content"]
            dec = read(d / "decision.json")
            votes.append(
                dict(
                    case=j["sid"],
                    **cost,
                    path=str(d),
                    invalid=dec.get("invalid", ""),
                    variant=dec.get("variant", ""),
                )
            )
        else:
            token = mask(j["group"], row)
            label = blind.pop(token)
            authors.append(
                dict(
                    case=j["sid"],
                    repeat=row["rep"],
                    arm=row["arms"][0],
                    history="",
                    mask=token,
                    run=str(d),
                    **measured(row, d.parents[2], label),
                )
            )
    assert not blind
    assert {k: sum(r[k] for r in audit_rows) for k in spent} == spent
    out.mkdir()
    save(out / "http.tsv", audit_rows)
    save(out / "decisions.tsv", votes)
    save(out / "authors.tsv", authors)
    write(
        out / "summary.json",
        {
            "resolved": dict(spent),
            "rejections": sum(r["rejected"] for r in audit_rows),
            "affected": sum(bool(r["rejected"]) for r in audit_rows),
            "decisions": dict(
                sum((Counter({k: r[k] for k in spent}) for r in votes), Counter())
            ),
            "authors": {
                a: stats([r for r in authors if r["arm"] == a])
                for a in sorted({r["arm"] for r in authors})
            },
        },
    )


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
