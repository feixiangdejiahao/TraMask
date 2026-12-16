"""Recheck frozen Construct evidence. Run from the repository root with a new output directory."""

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from fractions import Fraction
from pathlib import Path
from statistics import mean

BASE = Path("results/behavioral_masking")
STUDIES = Path("research")
# eviweave-repo-split-v1 in SHARED_CONTEXT_PACK.md, section 5. Diagnostic only.
DEV = {
    "S029",
    "S030",
    "S045",
    "S067",
    "S006",
    "S015",
    "S019",
    "S064",
    "S034",
    "S037",
    "S038",
    "S044",
}
VERSIONS = {"v2": "prepared", "v3": "lean", "v4": "lean_paired"}


def batch(name):
    return BASE / f"20261212_construct_{name}"


def read(path):
    return json.loads(path.read_text())


def rows(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f, delimiter="\t"))


def table(path, records):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(
            f, fieldnames=records[0], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(records)


def comparison(cases, key):
    groups = defaultdict(list)
    for row in cases:
        groups[row[key]].append(row)
    return {
        version: {
            "groups": len(groups),
            "hit_any": sum(any(r[version] for r in g) for g in groups.values()),
            "mean_hit_fraction": mean(
                mean(r[version] for r in g) for g in groups.values()
            ),
        }
        for version in VERSIONS
    }


def interval(cases):
    """Enumerate paired whole-repository bootstrap mean differences, with replacement."""
    groups = defaultdict(list)
    for row in cases:
        groups[row["repo"]].append(row["v4"] - row["v2"])
    changes = Counter(Fraction(sum(g), len(g)) for g in groups.values())
    counts = {0: 1}
    n = len(groups)
    for _ in range(n):
        updated = Counter()
        for total, freq in counts.items():
            for delta, weight in changes.items():
                updated[total + delta] += freq * weight
        counts = updated
    cumulative = 0
    cutoffs = []
    for delta, count in sorted(counts.items()):
        previous = cumulative
        cumulative += count
        for pct in [25, 975]:
            if previous * 1000 < n**n * pct <= cumulative * 1000:
                cutoffs.append(float(delta / n))
    return cutoffs


def provenance(sid, views):
    return {
        label + str(row["rank"]): row["sources"]
        for label, folder in zip("UCSX", views, strict=True)
        for row in read(Path(folder) / "cases" / sid / "selection.json")
    }


def requests_audit(calls, names):
    markers = re.compile(
        r"\bS\d{3}\b|evaluation_failures\.json|bench_criteria\.tsv|reference_patch|\[(?:f2p|p2p)\]",
        re.IGNORECASE,
    )
    hits = []
    for sid, path in calls:
        body = "\n".join(
            m["content"] for m in read(path)["messages"] if m["role"] == "user"
        ).casefold()
        if markers.search(body) or any(name in body for name in names[sid]):
            hits.append(str(path))
    return {
        "requests": len(calls),
        "names": sum(map(len, names.values())),
        "matches": hits,
    }


def trace(slot, question, origins, calls):
    sid, rank = slot["case"], int(slot["slot_rank"])
    assert rank == question["rank"]
    tags = question["sources"].split()
    source = " ".join(origins[tag] for tag in tags)
    assert (
        sorted(set(map(int, re.findall(r"\bP(\d+)\b", source))))
        == question["pair_ranks"]
    )
    row = {
        "case": sid,
        "slot": rank,
        "status": slot["status"],
        "views": "".join(sorted({t[0] for t in tags})),
        "origins": "".join(sorted(set(re.findall(r"\b([AHPD])\d+\b", source)))),
        "pairs": ",".join(map(str, question["pair_ranks"])),
        "edit": re.search(r"\w+", question["binding"])[0],
        "tokens": int(slot["total_tokens"]),
        "reasoning": 0,
        "second_tokens": 0,
        "rejected_symbols": 0,
        "in_uses": 0,
        "in_question": 0,
    }
    agent = Path(slot["record"]).parent / "agent"
    for turn in range(1, int(slot["responses"]) + 1):
        req = agent / f"turn_{turn:02}_request.json"
        calls.append((sid, req))
        usage = read(agent / f"turn_{turn:02}_response.json")["usage"]
        row["reasoning"] += usage["completion_tokens_details"]["reasoning_tokens"]
        if turn == 2:
            row["second_tokens"] = usage["total_tokens"]
            messages = read(req)["messages"]
            error = messages[-1]["content"]
            if "PUBLIC_API_GUARD" in error:
                symbols = re.search(
                    r"imported symbol\(s\) (.*?) were introduced", error
                )[1].split(", ")
                uses = (
                    messages[1]["content"]
                    .split("RANKED USES", 1)[1]
                    .split("EARLIER USAGE", 1)[0]
                )
                row["rejected_symbols"] = len(symbols)
                for field, text in (
                    ("in_uses", uses),
                    ("in_question", question["contrast"]),
                ):
                    identifiers = set(re.findall(r"[a-zA-Z_]\w*", text))
                    row[field] = sum(symbol in identifiers for symbol in symbols)
    return row


def main(out):
    scores = {
        v: {r["case"]: r for r in rows(batch(f"{name}_score_n37_r01") / "evidence.tsv")}
        for v, name in VERSIONS.items()
    }
    metadata = {
        r["screen_id"]: r
        for r in read(BASE / "20261026_fragment_reuse_n88_r01/cases.json")["cases"]
    }
    woven = {
        r["case"]: set(map(int, re.findall(r"\d+", r["woven"])))
        for path in (STUDIES / "construct_budget_20261212").glob("woven_?.tsv")
        for r in rows(path)
    }
    inputs = batch("lean_inputs_n37_r01")
    views = read(inputs / "plan.json")["views"]
    cases, slots, calls, names = [], [], [], {}
    costs = batch("budget_costs_n37_r02")
    for r in rows(costs / "calls.tsv"):
        if r["status"] == "used" and not r["batch"].startswith("activation_"):
            filename = (
                "analysis_request.json"
                if r["batch"].startswith("intent_")
                else "request.json"
            )
            calls.append(
                (
                    r["call"].split("/")[0],
                    batch(r["batch"]) / "cases" / r["call"] / filename,
                )
            )
    static = read(costs / "summary.json")["used_by_stage"]
    static.pop("activation")
    slot_index = defaultdict(list)
    for slot in rows(batch("lean_paired_score_n37_r01") / "slots.tsv"):
        slot_index[slot["case"]].append(slot)
    for cost in rows(batch("lean_paired_compare_n37_r01") / "cases.tsv"):
        sid = cost["case"]
        original = read(
            BASE
            / "20261109_combination_alternatives_n88_r01"
            / "cases"
            / sid
            / "evaluation_failures.json"
        )
        names[sid] = {
            re.sub(r"^\[(?:f2p|p2p)\]\s*", "", t["name"]).casefold()
            for t in original["failed_tests"]
        }
        case = {
            "case": sid,
            "repo": metadata[sid]["repository"],
            "task": metadata[sid]["task"],
            "old_split": "dev" if sid in DEV else "former_holdout",
            "v2_tokens": int(cost["v2_full_tokens"]),
            "v4_tokens": int(cost["lean_full_tokens"]),
        }
        for version in VERSIONS:
            result = scores[version][sid]
            case[version] = int(result["status"] == "hit")
            case[version + "_ref"] = int(result["comparison"] == "contrast")
        chosen = int(scores["v4"][sid]["slot_rank"] or 0)
        origins = provenance(sid, views)
        questions = read(inputs / "cases" / sid / "selection.json")
        items = []
        for slot, q in zip(slot_index[sid], questions, strict=True):
            row = trace(slot, q, origins, calls)
            row["representative"] = int(row["slot"] == chosen)
            row["woven_mark"] = int(row["slot"] in woven[sid])
            items.append(row)
        case["distinct_edits"] = len({r["edit"] for r in items})
        case["woven"] = ",".join(map(str, sorted(woven[sid])))
        case["representative"] = chosen or ""
        case["aligned"] = int(chosen in woven[sid])
        cases.append(case)
        slots.extend(items)
    design = sum(r["total_tokens"] for r in static.values())
    assert design + sum(r["tokens"] for r in slots) == sum(
        r["v4_tokens"] for r in cases
    )
    groups = {}
    for group in ("dev", "former_holdout"):
        subset = [r for r in cases if r["old_split"] == group]
        groups[group] = {
            "n": len(subset),
            **{
                k: sum(r[k] for r in subset)
                for k in (
                    "v2",
                    "v3",
                    "v4",
                    "v2_ref",
                    "v3_ref",
                    "v4_ref",
                    "v2_tokens",
                    "v4_tokens",
                )
            },
        }
    reps = [r for r in slots if r["representative"]]
    summary = {
        "user_messages": requests_audit(calls, names),
        "historical_split": groups,
        "repository": comparison(cases, "repo"),
        "task": comparison(cases, "task"),
        "repo_bootstrap_v4_minus_v2": interval(cases),
        "static_tokens": {key: r["total_tokens"] for key, r in static.items()},
        "design_reasoning": sum(r["reasoning_tokens"] for r in static.values()),
        "generation_reasoning": sum(r["reasoning"] for r in slots),
        "second_turn_tokens": sum(r["second_tokens"] for r in slots),
        "symbol_rejection_tokens": sum(
            r["second_tokens"] for r in slots if r["rejected_symbols"]
        ),
        "symbol_counts": {
            k: sum(r[k] for r in slots)
            for k in ("rejected_symbols", "in_uses", "in_question")
        },
        "ten_distinct_edits": sum(r["distinct_edits"] == 10 for r in cases),
        "origins": {
            k: [sum(k in r["origins"] for r in records) for records in (slots, reps)]
            for k in "AHPD"
        },
        "views": {
            k: Counter(r["views"] for r in records)
            for k, records in (("all", slots), ("representative", reps))
        },
        "woven_by_hit": Counter(
            f"marked={int(bool(r['woven']))} hit={r['v4']}" for r in cases
        ),
        "marked_representatives": sum(r["aligned"] for r in cases),
        "representative_rank": Counter(r["slot"] for r in reps),
        "first_five_archived_tokens": design
        + sum(r["tokens"] for r in slots if r["slot"] <= 5),
    }
    out.mkdir(parents=True)
    table(out / "cases.tsv", cases)
    table(out / "slots.tsv", slots)
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
