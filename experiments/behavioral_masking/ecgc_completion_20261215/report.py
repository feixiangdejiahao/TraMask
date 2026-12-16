"""Join independent frozen labels. Keep service failures and rejected choices."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    ROOT,
    read_rows,
    save,
)
from experiments.behavioral_masking.ecgc_guidance_20261215.report import (
    COST,
    COUNTS,
    collect,
    summary,
)


def folder(key):
    return ROOT / ("20261215_ecgc_completion_" + key)


def measured(key, review):
    rows = collect(folder(key), folder(review))
    for row in rows:
        row["run"] = key
    return rows


def unfilled(plan, sid, rep, arm, refusal):
    http = plan / "requests" / sid / "http.json"
    reason = refusal["invalid"]
    status = read_json(http)["status"] if http.is_file() else reason
    return {
        "case": sid,
        "repeat": rep,
        "arm": arm,
        "rank": "",
        "request": "",
        "history": "",
        "mask": "",
        "status": f"decision {status}",
        **{k: 0 for k in COUNTS + COST},
        "note": reason,
        "run": plan.name,
    }


def complete(rows, base, plan, tests, arm):
    missing = read_json(tests / "skipped.json")
    shared = set(read_json(tests / "shared.json"))
    available = {(r["case"], r["repeat"]): r for r in rows}
    for sid in read_json(plan / "choices.json"):
        for rep in (1, 2):
            key = sid, rep
            if sid in missing:
                yield unfilled(plan, sid, rep, arm, missing[sid])
            elif sid in shared:
                yield dict(base[key], arm=arm)
            else:
                yield available.pop(key)
    assert not available


def stats(rows):
    info = summary(rows)
    info.update(
        paired_separates=sum(r["paired"] * r["separates"] for r in rows),
        parsed_hit=sum(r["named"] * r["hit"] for r in rows),
        clean_pairs=sum(r["named"] * r["paired"] * r["separates"] for r in rows),
        http_429=sum(r["status"] == 429 for r in rows),
        unassigned=sum(str(r["status"]).startswith("decision") for r in rows),
    )
    return info


def costs(directory, keep):
    counts = Counter()
    for sid in keep:
        loc = directory / "requests" / sid
        value = loc / "usage.json"
        counts["allocated"] += 1
        if value.is_file():
            u = read_json(value)["usage"]
            counts.update(
                replies=1,
                prompt=u["prompt_tokens"],
                total=u["total_tokens"],
                reasoning=u["completion_tokens_details"]["reasoning_tokens"],
            )
        if (loc / "http.json").is_file():
            counts["429"] += read_json(loc / "http.json")["status"] == 429
    return dict(counts)


def paired_evidence(rows, previous):
    agreed = [r for r in rows if r["answered"]]
    result = {
        "n": len(agreed),
        "hit": sum(r["hit"] for r in agreed),
        "reasoning": sum(r["reasoning"] for r in agreed),
    }
    for label in ("prose", "D", "E"):
        pairs = [(r, previous[r["case"], r["repeat"], label]) for r in agreed]
        result[label] = {
            "hit": sum(int(h["hit"]) for _, h in pairs),
            "gained": [
                r["case"] + "." + str(r["repeat"])
                for r, h in pairs
                if r["hit"] > int(h["hit"])
            ],
            "lost": [
                r["case"] + "." + str(r["repeat"])
                for r, h in pairs
                if r["hit"] < int(h["hit"])
            ],
            "reasoning": sum(int(h["reasoning"]) for _, h in pairs),
        }
    return result


def by_case(base, previous):
    result = []
    for sid in sorted({k[0] for k in base}):
        r = {"case": sid}
        for t in ("prose", "D", "E"):
            r[t] = sum(int(previous[sid, i, t]["hit"]) for i in (1, 2))
        for i in (1, 2):
            cur = base[sid, i]
            for key in ("status", "hit", "separates", "paired", "named", "reasoning"):
                r[f"P{i}_{key}"] = cur[key]
        result.append(r)
    return result


def main(out):
    pure = measured("trial_r01", "blind_review_r01")
    auxiliary = measured("protocol_r01", "protocol_blind_review_r01")
    base = {(r["case"], r["repeat"]): r for r in pure if r["arm"] == "P"}
    assert len(base) == 26
    panel = read_json(folder("panel_r02") / "inputs.json")["cases"]
    gaps = [sid for sid, item in panel.items() if not item["offer"]]
    for r in pure:
        if r["arm"].startswith("R"):
            r["rank"] = int(r["arm"][1:])
    native = measured("native_r01", "native_blind_review_r01")
    rows = pure + auxiliary + native
    for arm, key, plan_key in (
        ("L", "semantic", "plan"),
        ("X", "supplement", "contract"),
    ):
        observed = measured(key + "_r01", key + "_blind_review_r01")
        full = list(
            complete(
                observed, base, folder(plan_key + "_r01"), folder(key + "_r01"), arm
            )
        )
        rows.extend(full)
        mapped = {(r["case"], r["repeat"]): r for r in full}
        policy = "M" if arm == "L" else "C"
        rows.extend(
            dict(mapped[k] if k[0] in gaps else row, arm=policy)
            for k, row in base.items()
        )
    for arm in ("P", "L", "M", "C"):
        assert sum(row["arm"] == arm for row in rows) == 26
    old = read_rows(ROOT / "20261215_ecgc_guidance_evaluation_r02/results.tsv")
    prose = read_rows(ROOT / "20261215_construct_format_view_r01/reviewed.tsv")
    previous = {(r["case"], int(r["repeat"]), r["arm"]): r for r in old + prose}
    comparisons = []
    for r in rows:
        if r["arm"] not in ("P", "L", "M", "C"):
            continue
        sid, rep = r["case"], r["repeat"]
        item = {
            k: r[k]
            for k in (
                "case",
                "repeat",
                "arm",
                "run",
                "request",
                "status",
                "hit",
                "separates",
                "paired",
                "named",
                "reasoning",
            )
        }
        for label in ("prose", "D", "E"):
            h = previous[sid, rep, label]
            item[label + "_hit"] = int(h["hit"])
            item[label + "_reasoning"] = int(h["reasoning"])
        comparisons.append(item)
    groups = sorted({r["arm"] for r in rows})
    by = {a: [r for r in rows if r["arm"] == a] for a in groups}
    out.mkdir()
    save(out / "case.tsv", by_case(base, previous))
    save(
        out / "results.tsv",
        sorted(rows, key=lambda r: (r["case"], r["arm"], r["repeat"])),
    )
    save(
        out / "comparison.tsv",
        sorted(comparisons, key=lambda r: (r["case"], r["repeat"], r["arm"])),
    )
    write_json(
        out / "summary.json",
        {
            "same_positions_with_author_response": {
                a: paired_evidence(by[a], previous) for a in ("P", "L", "M", "C")
            },
            "allocated": {a: stats(by[a]) for a in groups},
            "program_offer": {
                label: stats([r for r in by["P"] if (r["case"] in gaps) == gap])
                for label, gap in (("present", False), ("absent", True))
            },
            "novel": {
                a: stats([r for r in by[a] if r["case"] not in ("S041", "S045")])
                for a in groups
            },
            "decisions": {
                "L": costs(folder("plan_r01"), panel),
                "M": costs(folder("plan_r01"), gaps),
                "C": costs(folder("contract_r01"), gaps),
            },
        },
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
