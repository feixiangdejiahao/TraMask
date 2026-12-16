"""Join blinded judgements only after generation and evaluation have been frozen."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from itertools import product
from pathlib import Path
from statistics import mean, median

from eviweave.artifacts import read_json, write_json

ROOT = Path("results/behavioral_masking")
DOC = Path("research/construct_format_20261215")
BASE = "20261215_construct_format_"
ARMS = ("pair", "prose", "card", "delta", "local")
COUNT = (
    "sent",
    "answered",
    "wrapped",
    "named",
    "runnable",
    "clean_hit",
    "comparable",
    "design",
    "paired",
    "hit",
    "variant",
    "variant_only",
    "other",
    "any_hit",
    "separates",
    "raw",
    "raw_miss",
)
COST = ("prompt", "cached", "reasoning", "visible", "total", "seconds")


def read_rows(path):
    with path.open() as f:
        return list(csv.DictReader(f, delimiter="\t"))


def save(path, rows):
    with path.open("x") as f:
        writer = csv.DictWriter(
            f, fieldnames=list(rows[0]), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def collect(rep, labels):
    src = ROOT / f"{BASE}gen_r{rep:02}"
    run = ROOT / f"{BASE}exec_r{rep:02}"
    protocol = read_json(src / "protocol.json")
    assert protocol["cards"] == read_json(DOC / "cards.json")
    assert read_json(run / "checked.json")["same_code"]
    meta = {
        x["case"]: x
        for x in read_rows(ROOT / "20261215_combination_downstream_r01/legacy.tsv")
    }
    obs = {}
    for file in run.glob("S*/run/summary.tsv"):
        for row in read_rows(file):
            obs[row["case"], row["arm"]] = row
    for sid, arm, mask in protocol["order"]:
        d = src / "requests" / sid / arm
        record = read_json(d / "trial.json")
        assert (
            record["arm"] == mask and record["case"] == sid and record["repeat"] == rep
        )
        label = labels[sid, rep, mask]
        hit = label["target"]
        ref = label["reference"]
        assert hit in ("both", "original", "transferred", "none")
        assert ref in ("separates", "same", "blocked", "na") and (hit == "none") == (
            ref == "na"
        )
        assert all(label[k] in {"0", "1"} for k in ("design", "paired", "other"))
        assert label["paired"] <= label["design"]
        ok = record["ok"]
        assert ok == ((sid, mask) in obs)
        if not ok:
            assert hit == "none"
        o = obs.get((sid, mask), {})
        measured = (d / "usage.json").exists()
        raw = o.get("raw_diff") == "True"
        output = {
            "case": sid,
            "repo": meta[sid]["repo"],
            "task": meta[sid]["task"],
            "repeat": rep,
            "mask": mask,
            "arm": arm,
            "sent": int((d / "request.json").is_file()),
            "answered": int(measured),
            "wrapped": int(ok),
            "named": int(o.get("named") == "True"),
            "runnable": int(o.get("runnable") == "True"),
            "clean_hit": int(
                ref == "separates"
                and o.get("runnable") == "True"
                and o.get("named") == "True"
            ),
            "code_sha256": o.get("code_sha256", ""),
            **{k: o.get(k, "") for k in ("D0_status", "D_status", "R_status")},
            "comparable": int(o.get("raw_diff") in ("True", "False")),
            "design": int(label["design"]),
            "paired": int(label["paired"]),
            "hit": int(hit != "none"),
            "variant": int(hit in ("both", "transferred")),
            "variant_only": int(hit == "transferred"),
            "other": int(label["other"]),
            "any_hit": int(hit != "none" or label["other"] == "1"),
            "separates": int(ref == "separates"),
            "raw": int(raw),
            "raw_miss": int(raw and hit == "none" and label["other"] == "0"),
            "target": hit,
            "reference": ref,
            "reason": record["reason"],
            "note": label["note"],
        }
        if measured:
            info = read_json(d / "usage.json")
            u = info["usage"]
            reason = u["completion_tokens_details"]["reasoning_tokens"]
            output.update(
                prompt=u["prompt_tokens"],
                cached=u["prompt_tokens_details"]["cached_tokens"],
                reasoning=reason,
                visible=u["completion_tokens"] - reason,
                total=u["total_tokens"],
                seconds=read_json(d / "http.json")["seconds"],
                response_model=info["response_model"],
                finish=info["finish_reason"],
            )
        else:
            output.update({k: None for k in COST}, response_model=None, finish=None)
        yield output


def stats(rows):
    measured = [r for r in rows if r["answered"]]
    return dict(
        n=len(rows),
        **{k: sum(x[k] for x in rows) for k in COUNT},
        **{
            k: round(mean(x[k] for x in measured), 2) if measured else None
            for k in COST
        },
        median_reason=median(x["reasoning"] for x in measured) if measured else None,
        median_seconds=median(x["seconds"] for x in measured) if measured else None,
        tokens=sum(x["total"] for x in measured),
    )


def paired(rows, control, treatment):
    pairs = defaultdict(dict)
    for r in rows:
        pairs[r["case"], r["repeat"]][r["arm"]] = r
    both = [(d[control], d[treatment]) for d in pairs.values()]
    costs = [(a, b) for a, b in both if a["answered"] and b["answered"]]
    clusters = Counter()
    for a, b in both:
        clusters[a["repo"]] += b["hit"] - a["hit"]
    values = [n for n in clusters.values() if n]
    tail = sum(
        abs(sum(x * y for x, y in zip(values, signs))) >= abs(sum(values))
        for signs in product((-1, 1), repeat=len(values))
    )
    return dict(
        control=control,
        treatment=treatment,
        gains=[f"{b['case']}.{b['repeat']}" for a, b in both if b["hit"] > a["hit"]],
        losses=[f"{b['case']}.{b['repeat']}" for a, b in both if b["hit"] < a["hit"]],
        repo_sign_p=tail / (2 ** len(values)),
        cost_pairs=len(costs),
        **{
            k: {
                "fewer": sum(b[k] < a[k] for a, b in costs),
                "pct": round(
                    100
                    * (sum(b[k] for a, b in costs) / sum(a[k] for a, b in costs) - 1),
                    2,
                ),
                "median_delta": round(median(b[k] - a[k] for a, b in costs), 2),
            }
            for k in ("reasoning", "total", "seconds")
        },
    )


def main(out, repeats):
    reviews = [r for path in (DOC / "reviews").glob("*.tsv") for r in read_rows(path)]
    labels = {(r["case"], int(r["repeat"]), r["mask"]): r for r in reviews}
    assert len(labels) == len(reviews)
    rows = [row for rep in range(1, repeats + 1) for row in collect(rep, labels)]
    groups = defaultdict(list)
    for r in rows:
        groups[r["case"], r["arm"]].append(r)
    assert all(len(rs) == repeats for rs in groups.values())
    assert len(groups) == len(ARMS) * len(read_json(DOC / "cards.json"))
    by_case = [
        dict(case=sid, arm=arm, **stats(rs))
        for (sid, arm), rs in sorted(groups.items())
    ]
    totals = []
    for arm in ARMS:
        part = [r for r in rows if r["arm"] == arm]
        totals.append(
            dict(
                arm=arm,
                **stats(part),
                at_least_one=sum(r["hit"] > 0 for r in by_case if r["arm"] == arm),
                all_hit=sum(r["hit"] == repeats for r in by_case if r["arm"] == arm),
            )
        )
    summary = {
        "cases": len({r["case"] for r in rows}),
        "tasks": len({r["task"] for r in rows}),
        "repos": len({r["repo"] for r in rows}),
        "tokens": sum(r["tokens"] for r in totals),
        "models": dict(Counter(r["response_model"] for r in rows)),
        "arms": totals,
        "per_repeat": [
            dict(
                repeat=i,
                arm=a,
                **stats([x for x in rows if x["arm"] == a and x["repeat"] == i]),
            )
            for i in range(1, repeats + 1)
            for a in ARMS
        ],
        "comparisons": [
            paired(rows, a, b)
            for a, b in [
                ("pair", "card"),
                ("prose", "card"),
                ("card", "delta"),
                ("card", "local"),
                ("pair", "local"),
                ("pair", "prose"),
                ("pair", "delta"),
            ]
        ],
    }
    out.mkdir()
    save(
        out / "probes.tsv",
        sorted(rows, key=lambda r: (r["case"], r["repeat"], r["arm"])),
    )
    save(out / "cases.tsv", by_case)
    save(out / "arms.tsv", totals)
    write_json(out / "summary.json", summary)
    print(json.dumps(totals, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--repeats", type=int, choices=(1, 2), default=2)
    a = parser.parse_args()
    main(a.out, a.repeats)
