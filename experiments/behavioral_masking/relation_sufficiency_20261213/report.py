"""Join blinded reviews to the exact requests and frozen executions, without scoring repeats as new coverage."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import mean, median

from eviweave.artifacts import read_json, write_json
from eviweave.relation_probe import SYSTEM
from experiments.behavioral_masking.construct_default_20261213.report import read_rows
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.relation_sufficiency_20261213.blind import (
    group_id,
    labels,
)
from experiments.behavioral_masking.relation_sufficiency_20261213.generate import (
    GENERAL,
    LATER,
    materials,
    panel,
)

ARMS = ("ab", "relation")
FIELDS = ("intent", "moved", "original")
COST = ("prompt_tokens", "reasoning_tokens", "completion_tokens", "seconds")


def key(r):
    return r["case"], int(r["rank"]), int(r["repeat"]), r["arm"]


def names(items):
    return " ".join(sorted(items)) or "-"


def gaps(field):
    return set() if field == "-" else set(field.split())


def collect(mode, gen, run, reviews):
    info = read_json(gen / "protocol.json")
    data = read_json(run / "summary.json")
    if info["mode"] != mode or Path(data["source"]).name != gen.name:
        raise ValueError("Wrong replay or generation")
    edit = mode == "edit"
    selection = panel("primary" if edit else mode)
    expected = {
        (sid, row["rank"]): (row, match, texts)
        for sid, _, row, match, texts in materials(selection, edit=edit)
    }
    frozen = {key(r): r["code"] for r in read_json(gen / "frozen.json")}
    status = {key(r): r["error"] for r in read_rows(gen / "requests.tsv")}
    results = {key(r): r for r in read_rows(run / "summary.tsv")}
    if frozen.keys() != results.keys() or len(frozen) != data["trials"]:
        raise ValueError("Missing replay")
    for p in info["pairs"]:
        sid, rank = p["case"], p["rank"]
        row, match, texts = expected.pop((sid, rank))
        if (
            p["identity"] != row["complete_identity"]
            or match != p["match"]
            or p["origin"] != row["origin"]
        ):
            raise ValueError("Different evidence")
        for rep in range(1, info["repeats"] + 1):
            gid = group_id(mode, sid, rank, rep)
            mapping = {"edit": "edit"} if edit else labels(gid)
            for label, arm in mapping.items():
                t = sid, rank, rep, arm
                error = status.pop(t)
                d = gen / sid / f"P{rank}" / str(rep) / arm
                req = read_json(d / "request.json")
                messages = [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": texts[arm]},
                ]
                if req != {
                    "model": "ds/deepseek-flash",
                    "temperature": 0,
                    "response_format": {"type": "json_object"},
                    "stream": False,
                    "messages": messages,
                }:
                    raise ValueError(f"Unmatched input: {d}")
                judgment = reviews.pop((gid, label))
                if error:
                    if judgment["category"] != "invalid" or t in results:
                        raise ValueError(f"Inconsistent failure: {d}")
                    result = {"raw_diff": ""}
                else:
                    result = results[t]
                    if sha256(frozen[t].encode()).hexdigest() != result["code_sha256"]:
                        raise ValueError(f"Changed code: {d}")
                usage = (
                    None
                    if error and not (d / "usage.json").exists()
                    else read_json(d / "usage.json")["usage"]
                )
                seconds = (
                    None
                    if error and not (d / "http.json").exists()
                    else read_json(d / "http.json")["seconds"]
                )
                gs = {k: gaps(judgment[k]) for k in FIELDS}
                hits = gs["moved"] | gs["original"]
                if (
                    bool(hits) != (judgment["category"] == "hit")
                    or not hits <= gs["intent"]
                ):
                    raise ValueError(f"Inconsistent judgment: {judgment}")
                for k in ("moved", "original"):
                    raw = "transferred" if k == "moved" else "original"
                    if gs[k] and result[raw + "_raw_diff"] != "True":
                        raise ValueError(f"Unobserved difference: {judgment}")
                yield {
                    "mode": mode,
                    "case": sid,
                    "rank": rank,
                    "repeat": rep,
                    "arm": arm,
                    "origin": p["origin"],
                    "identity": p["identity"],
                    **judgment,
                    "any_hit": names(hits),
                    "comparable": int(bool(result["raw_diff"])),
                    "raw_diff": int(result["raw_diff"] == "True"),
                    "error": error,
                    "prompt_tokens": usage and usage["prompt_tokens"],
                    "reasoning_tokens": usage
                    and usage["completion_tokens_details"]["reasoning_tokens"],
                    "completion_tokens": usage and usage["completion_tokens"],
                    "seconds": seconds,
                }
    if expected or status:
        raise ValueError("Incomplete panel")


def stats(rows):
    res = {}
    winners = {}
    for arm in ARMS:
        subset = [r for r in rows if r["arm"] == arm]
        cost = {k: [r[k] for r in subset if r[k] is not None] for k in COST}
        res[arm] = {
            "n": len(subset),
            "cases": len({r["case"] for r in subset}),
            "outcomes": dict(Counter(r["category"] for r in subset)),
            "comparable": sum(r["comparable"] for r in subset),
            "raw_diff": sum(r["raw_diff"] for r in subset),
            "aligned": sum(r["aligned"] == "1" for r in subset),
            "aligned_n": sum(r["aligned"] != "-" for r in subset),
            "moved_aligned": sum(
                r["aligned"] == "1" and r["moved"] != "-" for r in subset
            ),
            "original_only": sum(
                r["moved"] == "-" and r["original"] != "-" for r in subset
            ),
            "moved_only": sum(
                r["moved"] != "-" and r["original"] == "-" for r in subset
            ),
            "cost_n": {k: len(v) for k, v in cost.items()},
            "means": {k: round(mean(v), 2) if v else None for k, v in cost.items()},
            "medians": {k: median(v) if v else None for k, v in cost.items()},
        }
        winners[arm] = {}
        for k in (*FIELDS, "any_hit"):
            target = [r for r in subset if r[k] != "-"]
            winners[arm][k] = {r["key"] for r in target}
            res[arm][k] = {
                "probes": len(target),
                "cases": len({r["case"] for r in target}),
                "gaps": len({(r["case"], g) for r in target for g in gaps(r[k])}),
            }
    res["paired"] = {}
    for field, a in winners["ab"].items():
        b = winners["relation"][field]
        res["paired"][field] = {
            "both": len(a & b),
            "ab_only": sorted(a - b),
            "relation_only": sorted(b - a),
        }
    return res


def first_supported(rows, targets):
    results = []
    for row in rows:
        for g in targets[row["case"], row["identity"]]:
            results.append(
                {
                    "case": row["case"],
                    "rank": row["rank"],
                    "family": g,
                    "arm": row["arm"],
                    "origin": row["origin"],
                    "mode": row["mode"],
                    **{k: int(g in gaps(row[k])) for k in (*FIELDS, "any_hit")},
                    "key": row["key"],
                    "why": row["why"],
                }
            )
    return results


def stability(rows):
    counts = defaultdict(Counter)
    for row in rows:
        k = row["case"], row["rank"], row["origin"], row["arm"]
        counts[k].update({"n": 1, "aligned": int(row["aligned"])})
        counts[k].update({k: int(row[k] != "-") for k in (*FIELDS, "any_hit")})
    return [
        dict(case=sid, rank=p, origin=o, arm=a, **v)
        for (sid, p, o, a), v in sorted(counts.items())
    ]


def analyze(runs, judgments, out):
    reviews = {(j["key"], j["label"]): j for j in read_rows(judgments)}
    rows = [r for mode, gen, run in runs for r in collect(mode, gen, run, reviews)]
    if reviews or len(rows) != len(read_rows(judgments)):
        raise ValueError("Unmatched reviews")
    edits = [r for r in rows if r["mode"] == "edit"]
    rows = [r for r in rows if r["mode"] != "edit"]
    targets = defaultdict(list)
    registered = set()
    for r in read_rows(LATER.parent / "evaluation/per_gap.tsv"):
        registered.add((r["case"], r["family"]))
        if k := r["experimental_first_confirmed_pair"]:
            targets[r["case"], k].append(r["family"])
    for row in rows + edits:
        if any((row["case"], g) not in registered for g in gaps(row["intent"])):
            raise ValueError("Unknown family")
    budget = Counter((r["case"], r["arm"]) for r in rows)
    budget.update((r["case"], "relation") for r in edits)
    if max(budget.values()) > 10:
        raise ValueError("Exceeded probe budget")
    first = [r for r in rows if r["mode"] != "repeat"]
    direct = [r for r in rows if r["origin"] not in (GENERAL, "declared_member")]
    subsets = {
        "first": first,
        "primary": [r for r in first if r["mode"] == "primary"],
        "coverage": [r for r in first if r["mode"] == "coverage"],
        "primary_dedicated": [r for r in direct if r["mode"] == "primary"],
        "primary_general": [
            r for r in first if r["mode"] == "primary" and r["origin"] == GENERAL
        ],
        "dedicated_all": direct,
        "repeat": [r for r in direct if r["mode"] == "repeat"],
        "first_supported": [r for r in first if (r["case"], r["identity"]) in targets],
    }
    cert = first_supported(first, targets)
    by_gap = {}
    for arm in ARMS:
        selection = [r for r in cert if r["arm"] == arm]
        by_gap[arm] = {
            "n": len(selection),
            "cases": len({r["case"] for r in selection}),
        }
        for k in (*FIELDS, "any_hit"):
            by_gap[arm][k] = [f"{r['case']}/{r['family']}" for r in selection if r[k]]
    rates = stability(direct)
    if any(r["n"] != 3 for r in rates):
        raise ValueError("Missing paired repeats")
    result = {
        "max_budget_including_edits": max(budget.values()),
        "extra_edits": len(edits),
        "trials": len(rows),
        "on_matching_pair": by_gap,
        **{k: stats(v) for k, v in subsets.items()},
    }
    out.mkdir(parents=True)
    table(out / "probes.tsv", rows)
    table(out / "edits.tsv", edits)
    table(out / "per_gap.tsv", cert)
    table(out / "stability.tsv", rates)
    write_json(out / "summary.json", result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ["primary", "coverage", "repeat", "edit"]:
        p.add_argument(
            "--" + k, nargs=2, type=Path, required=True, metavar=("GEN", "RUN")
        )
    p.add_argument("judgments", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    analyze(
        [(k, *vars(args)[k]) for k in ("primary", "coverage", "repeat", "edit")],
        args.judgments,
        args.out,
    )
