"""Join task-level reviews to the exact pair, Trace candidate and selected program slot."""

import argparse
from collections import Counter
from math import comb
from pathlib import Path
from statistics import mean

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_guided_20261213.compare import by_case
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from research.v6_host_graft_20261206.case_inputs import RESULTS_BM

REVIEW = Path("research/construct_upstream_20261213")
RUNS = {
    "r13": "20261213_score_recheck_r01/r13/real",
    "baseline": "20261213_construct_default_r01",
    "guided": "20261213_construct_guided_r01",
    "contrast1": "20261213_construct_contrast_r01",
    "fixed1": "20261213_construct_interleave_r01",
    "contrast2": "20261213_construct_contrast_r02",
    "fixed2": "20261213_construct_interleave_r02",
}


def reviews(group):
    return [r for part in "abcd" for r in read_rows(REVIEW / f"{part}_{group}.tsv")]


def numbers(text):
    return {int(v) for v in text.split()}


def joined():
    scores = {
        k: by_case(RESULTS_BM / d / "score/evidence.tsv") for k, d in RUNS.items()
    }
    raw = reviews("pairs")
    pairs = {(r["case"], int(r["p"])): r for r in raw}
    cases = reviews("cases")
    tasks = {r["case"]: r for r in cases}
    if (
        len(pairs) != len(raw)
        or len(tasks) != len(cases)
        or set(tasks) != set(scores["contrast2"])
    ):
        raise ValueError("pair or case partition mismatch")
    result, ledger = [], []
    for sid, r in sorted(tasks.items()):
        path = RESULTS_BM / RUNS["contrast2"] / "plan/cases" / sid
        ev = read_json(path / "evidence.json")
        rows = read_json(path / "suggestions.json")
        selected = read_json(path / "selection.json")
        tr = numbers(r["trace_r"])
        other = numbers(r["other_r"])
        eligible = tr | other
        chosen = {i: [] for i in range(1, len(rows) + 1)}
        for s in selected:
            if "invalid" not in s:
                for i in s["row_ids"]:
                    chosen[i].append(s["rank"])
        seen = {i for i, q in chosen.items() if q}
        if not eligible <= chosen.keys() or any(
            (rows[i - 1]["view"] == "trace") != (i in tr) for i in eligible
        ):
            raise ValueError(f"{sid}: check candidate identity")
        level = {}
        for item in ev["pairs"]:
            p = item["rank"]
            j = pairs.pop((sid, p))
            level[p] = int(j["gap"])
            label = j["hint"]
            if (
                (not ev["hints"].get(str(p))) != (label == "N")
                or level[p] not in (0, 1, 2)
                or label not in ("W", "N", "G", "E")
                or (not level[p] and label == "G")
            ):
                raise ValueError((sid, p, j))
            cited = {i for i, u in enumerate(rows, 1) if u["pair"] == p}
            ledger.append(
                dict(
                    **j,
                    A=item["A"]["name"],
                    B=item["B"]["name"],
                    trace_citations=len(cited),
                    selected_citations=len(cited & seen),
                    eligible_citations=len(cited & tr),
                    hints=" / ".join(ev["hints"].get(str(p), [])),
                )
            )
        high = max(level.values())
        if level[int(r["best"])] != high:
            raise ValueError(f"{sid} inconsistent best pair")
        direct = {k: int(v[sid]["judgment"] == "direct") for k, v in scores.items()}
        slots = {j for i in eligible for j in chosen[i]}
        primary = scores["contrast2"][sid]["slot_rank"]
        flags = {q["hint"] for q in ledger if q["case"] == sid}
        target = {i for i, x in level.items() if x == 2}
        cited_target = {i for i, u in enumerate(rows, 1) if u["pair"] in target}
        result.append(
            dict(
                case=sid,
                level=high,
                best=r["best"],
                pairs=len(level),
                reasonable=sum(g > 0 for g in level.values()),
                target=len(target),
                useful_hint=int("G" in flags),
                wrong=int("E" in flags),
                guided_target=int(
                    any(
                        q["gap"] == "2" and q["hint"] == "G"
                        for q in ledger
                        if q["case"] == sid
                    )
                ),
                cites_target=int(bool(cited_target)),
                eligible_cites_target=int(bool(cited_target & tr)),
                trace_r=r["trace_r"],
                other_r=r["other_r"],
                trace=int(bool(tr)),
                other=int(bool(other)),
                eligible=int(bool(eligible)),
                trace_selected=int(bool(tr & seen)),
                selected=int(bool(slots)),
                slots=" ".join(map(str, sorted(slots))),
                credited_slot=primary,
                hit_slot_labeled=int(
                    bool(direct["contrast2"]) and int(primary) in slots
                ),
                **direct,
                example=r["example"],
                analysis=r["analysis"],
            )
        )
    if pairs:
        raise ValueError(f"unmatched P: {list(pairs)}")
    return result, ledger


def counts(tasks):
    return dict(
        n=len(tasks),
        **{
            key: sum(r[key] for r in tasks)
            for key in (
                "pairs",
                "reasonable",
                "target",
                "useful_hint",
                "wrong",
                "guided_target",
                "cites_target",
                "eligible_cites_target",
                "trace",
                "other",
                "eligible",
                "trace_selected",
                "selected",
                "hit_slot_labeled",
                *RUNS,
            )
        },
    )


def rollup(tasks, ledger):
    summary = {
        "all": counts(tasks),
        "task_level": Counter(r["level"] for r in tasks),
        "pair_level": Counter(r["gap"] for r in ledger),
        "hint": Counter(r["hint"] for r in ledger),
    }
    judged = [r for r in tasks if r["case"] != "S044"]
    for key, group in {
        "known": judged,
        "target": [r for r in judged if r["level"] == 2],
        "no_target": [r for r in judged if r["level"] != 2],
        "lost": [r for r in judged if r["baseline"] and not r["contrast2"]],
        "lost_r13": [r for r in judged if r["r13"] and not r["contrast2"]],
    }.items():
        summary[key] = counts(group)
        summary[key]["no_candidate"] = [r["case"] for r in group if not r["eligible"]]
        summary[key]["not_selected"] = [
            r["case"] for r in group if r["eligible"] and not r["selected"]
        ]
        summary[key]["selected_miss"] = [
            r["case"] for r in group if r["selected"] and not r["contrast2"]
        ]
    return summary


def paired(task_rows, control):
    labels = read_json(control / "protocol.json")["with_hints"]
    judgments = reviews("control")
    if len(judgments) != len(labels) or {r["case"] for r in judgments} != labels.keys():
        raise ValueError("control coverage")
    errors = {
        (r["case"], r["label"]): r["error"] for r in read_rows(control / "requests.tsv")
    }
    old = {r["case"]: r["trace"] for r in task_rows}
    out = []
    for r in sorted(judgments, key=lambda v: v["case"]):
        sid = r["case"]
        row = {"case": sid, "old": old[sid]}
        for label in "xy":
            group = "static" if label == labels[sid] else "plain"
            d = control / sid / label
            ids = numbers(r[label])
            err = errors[sid, label]
            n = 0 if err else len(read_json(d / "parsed.json")["uses"])
            if not ids <= set(range(1, n + 1)):
                raise ValueError((sid, label, ids))
            row[group] = int(bool(ids))
            row[group + "_rows"] = r[label]
            row[group + "_n"] = n
            row[group + "_error"] = err
            if (d / "usage.json").exists():
                usage = read_json(d / "usage.json")["usage"]
                row[group + "_tokens"] = usage["total_tokens"]
                row[group + "_reasoning"] = usage["completion_tokens_details"][
                    "reasoning_tokens"
                ]
        row["why"] = r["why"]
        out.append(row)
    judged = [r for r in out if r["case"] != "S044"]
    x = [r["case"] for r in judged if r["static"] and not r["plain"]]
    y = [r["case"] for r in judged if r["plain"] and not r["static"]]
    n = len(x) + len(y)
    summary = dict(
        n=len(judged),
        static_only=x,
        plain_only=y,
        p=min(1, 2 * sum(comb(n, i) for i in range(min(len(x), len(y)) + 1)) / 2**n),
        changed_same_prompt=[r["case"] for r in judged if r["static"] != r["old"]],
        **{k: sum(r[k] for r in judged) for k in ("old", "static", "plain")},
        errors={
            g: [r["case"] for r in out if r[g + "_error"]] for g in ("static", "plain")
        },
    )
    if all("static_tokens" in r and "plain_tokens" in r for r in out):
        summary["mean_all_requests"] = {
            g + "_" + k: mean(r[g + "_" + k] for r in out)
            for g in ("static", "plain")
            for k in ("tokens", "reasoning", "n")
        }
    return out, summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--control", type=Path)
    args = parser.parse_args()
    tasks, ledger = joined()
    summary = rollup(tasks, ledger)
    if args.control:
        experiments, summary["paired"] = paired(tasks, args.control)
    args.out.mkdir(parents=True)
    table(args.out / "cases.tsv", tasks)
    table(args.out / "pairs.tsv", ledger)
    if args.control:
        table(args.out / "paired.tsv", experiments)
    write_json(args.out / "summary.json", summary)
