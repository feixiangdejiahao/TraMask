"""Offline comparison of seven frozen Construct arms. No inference or replay."""

import argparse
import csv
import gzip
import json
import re
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_reuse_20261214.compare import (
    paired_changes,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save

ROOT = Path("results/behavioral_masking")
PREFIX = "20261214_construct_"
RUNS = {
    "G01": "grounded_r01",
    "G06": "grounded_r06",
    "Base": "reuse_base01",
    "Reuse": "reuse_reuse01",
    "R03": "binding_r03",
    "R04": "binding_r04",
    "R05": "binding_r05_receipts_r01",
}
PAIR = re.compile(r"\bP(\d+)\b")
EDIT = re.compile(r"\bC(\d+)\b")


def keyed(path):
    with path.open() as stream:
        return {r["case"]: r for r in csv.DictReader(stream, delimiter="\t")}


def mentions(text, ev):
    pairs = set(PAIR.findall(text)) & {str(x["rank"]) for x in ev["pairs"]}
    edits = set(EDIT.findall(text)) & {
        str(i + 1) for i in range(len(ev["check_blocks"]))
    }
    return len(pairs), len(edits)


def read_arm(name, path, reviews):
    scored = keyed(path / "score/evidence.tsv")
    if set(scored) != set(reviews):
        raise ValueError("Different cohort")
    budget = read_json(path / "score/budget.json")
    plan = read_json(path / "plan/plan.json")
    records, evidence, user = {}, {}, {}
    for sid, label in scored.items():
        if name in ("Base", "Reuse"):
            side = "base" if name == "Base" else "new"
            hit = int(reviews[sid][side + "_direct"])
            rep = int(reviews[sid][side + "_slot"]) if hit else 0
        else:
            hit = int(label["judgment"] == "direct")
            rep = int(label["slot_rank"]) if hit else 0
        folder = path / "plan/cases" / sid
        ev = evidence[sid] = read_json(folder / "evidence.json")
        q = read_json(folder / "design/request.json")
        user[sid] = q["messages"][1]["content"]
        selected = read_json(folder / "selection.json")
        rec = {
            "case": sid,
            "arm": name,
            "direct": hit,
            "representative_slot": rep,
            "pair_count": len(ev["pairs"]),
            "fixed": len(ev["changes"]),
            "supplied_edits": len(ev["check_blocks"]),
            "failed_design": int(sid in plan["failures"]),
            "selected": sum("invalid" not in item for item in selected),
            "user_chars": len(user[sid]),
            "system_chars": len(q["messages"][0]["content"]),
        }
        stats = Counter()
        for role, files in (
            ("design", (folder / "design").glob("response.json")),
            (
                "author",
                (path / "gen/cases" / sid).glob(
                    "agentic_construct/exec/*/agent/*response.json"
                ),
            ),
        ):
            for file in files:
                answer = read_json(file)
                usage = answer["usage"]
                thought = answer["choices"][0]["message"]["reasoning_content"] or ""
                stats[role + "_reasoning"] += usage["completion_tokens_details"][
                    "reasoning_tokens"
                ]
                stats[role + "_completion"] += usage["completion_tokens"]
                stats["tokens"] += usage["total_tokens"]
                if role == "design":
                    stats["P_thought"], stats["C_thought"] = mentions(thought, ev)
                    stats["design_reply"] = 1
        rec.update(
            {
                key: stats[key]
                for key in (
                    "tokens",
                    "design_reply",
                    "design_reasoning",
                    "design_completion",
                    "author_reasoning",
                    "author_completion",
                    "P_thought",
                    "C_thought",
                )
            }
        )
        if name.startswith("R0"):
            probes = read_json(path / "gen/cases" / sid / "frozen.json")["probes"]
            rec["admitted"] = len(probes)
            labels = [
                item["probe"]["tested_interaction"]
                for item in selected
                if "probe" in item
            ]
            pp, cc = mentions("\n".join(labels), ev)
            rec.update(P_written=pp, C_written=cc)
        else:
            # The split arms have structured assignments, not free-text labels.
            rec.update(admitted=None, P_written=None, C_written=None)
        records[sid] = rec
    if sum(t["tokens"] for t in records.values()) != budget["usage"]["total_tokens"]:
        raise ValueError(f"{name}: incomplete response accounting")
    return records, evidence, user


def evidence_diff(a, b):
    if [p["rank"] for p in a["pairs"]] != [p["rank"] for p in b["pairs"]]:
        raise ValueError("Different rank cohort")
    return {
        "different_pairs": sum(
            x != y for x, y in zip(a["pairs"], b["pairs"], strict=True)
        ),
        "different_links": sum(
            a["relations"].get(str(p["rank"])) != b["relations"].get(str(p["rank"]))
            for p in a["pairs"]
        ),
        "different_edits": int(a["check_blocks"] != b["check_blocks"]),
    }


def row_counts(name, common):
    """Count visible rows, including failures, in the frozen execution records."""
    run = PREFIX + RUNS[name]
    if name in ("Base", "Reuse"):
        folder = ROOT / (PREFIX + "reuse_capture_all_r02") / run
        events = folder.glob("*/*/events.json")
        event_path = ("D0", "event")
    else:
        events = (ROOT / run / "eval/cases").glob("*/*/observation.json")
        event_path = ("delivered_graft_ev",)
    all_records = Counter()
    for file in events:
        rec = read_json(file)
        event = rec
        for key in event_path:
            event = event[key]
        all_records["programs"] += 1
        # Missing or malformed observations are outcomes, not zero-row tables.
        match event:
            case {"value": {"rows": list() as rows}}:
                all_records["tables"] += 1
                all_records["rows"] += len(rows)
                all_records["over_five"] += len(rows) > 5
                if rec["case"] in common:
                    all_records["common_tables"] += 1
                    all_records["common_rows"] += len(rows)
                    all_records["common_over_five"] += len(rows) > 5
            case _:
                all_records["no_table"] += 1
    return all_records


def diagnosis(data, comparison, old_fixed):
    timeline = keyed(ROOT / (PREFIX + "grounded_diagnosis_r01") / "stability.tsv")
    common = [
        sid
        for sid in timeline
        if data["R04"][sid]["admitted"] and data["R05"][sid]["admitted"]
    ]
    labels = keyed(Path("research/construct_decline_20261215/lost.tsv"))
    if set(labels) != {x["case"] for x in comparison if x["Reuse"] and not x["R05"]}:
        raise ValueError("Not all lost deliveries classified")
    for sid, label in labels.items():
        if data["Reuse"][sid]["representative_slot"] != int(label["reuse_slot"]):
            raise ValueError(f"{sid} incorrect old representative")
    prior = {}
    for name, group in {
        "all_16": [s for s, t in timeline.items() if t["direct"] == "16"],
        "at_least_12": [s for s, t in timeline.items() if int(t["direct"]) >= 12],
        "one_to_eleven": [s for s, t in timeline.items() if 0 < int(t["direct"]) < 12],
        "none": [s for s, t in timeline.items() if not int(t["direct"])],
    }.items():
        prior[name] = {
            "cases": group,
            "direct": {a: sum(data[a][s]["direct"] for s in group) for a in RUNS},
        }

    prior_hits_retained = {}
    for arm, cutoff in (("R04", "R05"), ("R05", "R04")):
        prior_hits_retained[arm] = [
            s
            for s in common
            if 0 < data[arm][s]["representative_slot"] <= data[cutoff][s]["selected"]
        ]
    measures = (
        "direct",
        "admitted",
        "design_reasoning",
        "design_completion",
        "tokens",
        "pair_count",
        "supplied_edits",
        "P_thought",
        "C_thought",
        "P_written",
        "C_written",
    )
    return {
        "changed_material": {
            key: sum(x[key] for x in comparison)
            for key in (
                "different_pairs",
                "different_links",
                "different_edits",
                "R04_R05_same_user",
                "R03_R04_R05_same_material",
            )
        },
        "fixed_representatives": {
            arm: sum(
                data[arm][f["case"]]["representative_slot"] == 1 for f in old_fixed
            )
            for arm in ("G01", "G06")
        },
        "tables": {
            a: row_counts(a, common) for a in ("Base", "Reuse", "R03", "R04", "R05")
        },
        "historical_grounded": prior,
        "common_admitted": {
            "cases": common,
            "totals": {
                arm: {k: sum(data[arm][s][k] for s in common) for k in measures}
                for arm in ("R04", "R05")
            },
            "representatives_within_other_arm_count": prior_hits_retained,
        },
        "reuse_to_R05_review": Counter(t["stage"] for t in labels.values()),
    }


def study(out):
    reviews = keyed(ROOT / (PREFIX + "reuse_rechecked_r01") / "paired.tsv")
    data, ev, user = {}, {}, {}
    for name, suffix in RUNS.items():
        data[name], ev[name], user[name] = read_arm(
            name, ROOT / (PREFIX + suffix), reviews
        )
    comparison, old_fixed = [], []
    origins = Counter()
    for sid in reviews:
        new = ev["R05"][sid]
        entry = {"case": sid, **{n: data[n][sid]["direct"] for n in RUNS}}
        entry.update(evidence_diff(ev["Reuse"][sid], new))
        entry["R04_R05_same_user"] = int(user["R04"][sid] == user["R05"][sid])
        entry["R03_R04_R05_same_material"] = int(
            ev["R03"][sid] == ev["R04"][sid] == new
        )
        comparison.append(entry)
        if "input_scope" not in new:
            location = (
                ROOT
                / (PREFIX + "binding_materials_r01")
                / sid
                / "match_relations.json.gz"
            )
            with gzip.open(location) as f:
                rel = json.load(f)
            for p in new["pairs"]:
                (match,) = rel[p["complete_identity"]]
                origins[match["origin"]] += 1
        old = ev["G01"][sid]
        for rank, change in old["changes"].items():
            pair = next(p for p in old["pairs"] if str(p["rank"]) == rank)
            item = {"case": sid, "legacy_rank": rank, "change": change}
            for side in "AB":
                item[side + "_text_retained_at"] = " ".join(
                    f"P{p['rank']}.{key}"
                    for p in new["pairs"]
                    for key in "AB"
                    if pair[side]["text"] == p[key]["text"]
                )
            item.update({n: entry[n] for n in RUNS})
            old_fixed.append(item)
    fixed = {r["case"] for r in old_fixed}
    summary = {"relation_origins": origins, "arms": {}, "comparisons": {}}
    for name, arm in data.items():
        summary["arms"][name] = {
            "direct": sum(t["direct"] for t in arm.values()),
            "legacy_fixed_group_direct": sum(arm[sid]["direct"] for sid in fixed),
            "fixed_slots": sum(t["fixed"] for t in arm.values()),
            "reported_tokens": sum(t["tokens"] for t in arm.values()),
            "design_reasoning": sum(t["design_reasoning"] for t in arm.values()),
            "author_reasoning": sum(t["author_reasoning"] for t in arm.values()),
        }
    for a, b in (
        ("G01", "Base"),
        ("Base", "Reuse"),
        ("Reuse", "R03"),
        ("Reuse", "R04"),
        ("Reuse", "R05"),
        ("R04", "R05"),
    ):
        summary["comparisons"][a + "-" + b] = paired_changes(
            [{"case": r["case"], "change": r[b] - r[a]} for r in comparison]
        )
    summary.update(diagnosis(data, comparison, old_fixed))
    out.mkdir(parents=True)
    save(out / "arms.tsv", [r for arm in data.values() for r in arm.values()])
    save(out / "cases.tsv", comparison)
    save(out / "fixed.tsv", old_fixed)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    study(parser.parse_args().out)
