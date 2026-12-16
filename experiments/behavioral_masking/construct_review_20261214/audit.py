"""Replay the frozen inputs of the code review without generating tests or relabelling hits."""

import argparse
import json
import re
import sys
from collections import Counter
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from eviweave import probe
from eviweave.artifacts import read_json, write_json
from eviweave.context_material import _reuse_locations
from eviweave.grounded import design_input, experiments
from eviweave.slice_behavior import read_behavior_graph
from eviweave.usage_closure import usage_sites
from experiments.behavioral_masking.condition_selection_20261214.domain import rows
from experiments.behavioral_masking.construct_projection_20261212.score import CASES
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs

ROOT = Path("results/behavioral_masking")
PREFIX = "20261214_construct_reuse_"


def locations(run, tasks):
    old = {
        (d["case"], int(d["pair"])): d
        for d in rows(ROOT / (PREFIX + "attribution_r02") / "locations.tsv")
    }
    for sid in CASES:
        folder = ROOT / (PREFIX + "materials_r01") / sid
        evidence = read_json(run / "plan/cases" / sid / "evidence.json")
        if "input_scope" in evidence:
            continue
        graph = read_behavior_graph(folder / "match_relations.json.gz")
        request = tasks[sid]["issue"]
        for pair in evidence["pairs"]:
            (match,) = graph[pair["complete_identity"]]
            if match["origin"] != "condition_coverage":
                continue
            n = pair["rank"]
            rel = match["relation"]
            if "usage_basis" in rel:
                # Evaluate fresh computation on exactly the same chosen fragments.
                del rel["usage_sites"]
                rel["usage_sites"] = usage_sites(pair["A"], pair["B"], rel)
            sites = {s: rel["operation_sites"][pair[s]["id"]]["sites"] for s in "AB"}
            new = list(_reuse_locations(pair, rel, sites, request))
            if (sid, n) not in old and not new:
                continue
            entry = old[sid, n]
            first = entry["locations"]
            result = {
                "case": sid,
                "pair": n,
                "type": entry["type"],
                "old": first,
                "new": " | ".join(new),
            }
            if "usage_basis" in rel:
                for key in ("old", "new"):
                    code = re.findall(rf"P{n}\.([AB]) L\d+ ([^|]*)", result[key])
                    imports = [s for s, c in code if c.startswith(("import ", "from "))]
                    uses = [
                        s for s, c in code if not c.startswith(("import ", "from "))
                    ]
                    result[key + "_imports"] = int(bool(imports))
                    result[key + "_import_only"] = int(bool(set(imports) - set(uses)))
                    result[key + "_sides"] = len({s for s, _ in code})
            else:
                result["old_op"] = first.split(" at ")[0].removeprefix("Check ")
                result["new_op"] = (
                    new[0].split(" (")[0].removeprefix("Argument difference at ")
                    if new
                    else ""
                )
                variants = {}
                for api in rel["common"]:
                    groups = []
                    for side in "AB":
                        raw = pair[side]["text"].encode()
                        groups.append(
                            {
                                tuple(
                                    (i["slot"], raw[slice(*i["range"])])
                                    for i in c["inputs"]
                                    if i["slot"] != "receiver"
                                )
                                for c in sites[side]
                                if c["api"] == api
                            }
                        )
                    a, b = groups
                    if a and b and len(a | b) > 1:
                        variants[api] = a == b
                result["old_candidates"] = " ".join(variants)
                result["original_same_set"] = int(variants[result["old_op"]])
            yield result


def check_roles(run):
    """Re-encode known source bindings in memory, without asking for a new plan."""
    count = 0
    for sid in CASES:
        case = run / "plan/cases" / sid
        evidence = read_json(case / "evidence.json")
        plan = read_json(case / "design/parsed.json")
        selected = read_json(case / "selection.json")
        for row, item in zip(plan["selected"], selected, strict=True):
            sources = {k: [] for k in ("keep", "control", "variant", "read")}
            for entry in item["basis"]:
                tag, roles = entry["use"].split(" for ")
                for field in roles.split(", "):
                    sources[field].append(tag)
            row["sources"] = sources
        assert experiments(plan, evidence) == selected, sid
        count += len(selected)
    return count


def submissions(run, tasks, report):
    spec = spec_from_file_location("eviweave.old_probe", run / "gen/probe.py")
    original = module_from_spec(spec)
    spec.loader.exec_module(original)
    stats = Counter()
    for sid in CASES:
        task = tasks[sid]
        case = run / "gen/cases" / sid
        example = read_json(case / "frozen.json")["probes"][0]
        options = {
            "slot_dest": example["target_dest"],
            "slot_cmd": example["delivered_slot"]["command"],
            "issue_text": task["issue"],
            "patch_added_files": task["patch_added_files"],
            "check_submission": True,
        }
        for receipt in sorted(
            case.glob("agentic_construct/exec/*/agent/turn_??_http.json")
        ):
            stats["second_turn"] += receipt.name.startswith("turn_02")
            code = read_json(receipt)["status"]
            if code != 200:
                stats[f"http_{code}"] += 1
                continue
            file = receipt.with_name(receipt.name.replace("_http", "_response"))
            msg = read_json(file)
            (call,) = msg["choices"][0]["message"]["tool_calls"]
            source = json.loads(call["function"]["arguments"])
            before, after = (
                module.wrap_stage3_atomic_test(source, **options)
                for module in (original, probe)
            )
            stats["answers"] += 1
            assert before["ok"] == after["ok"], file
            if before["ok"]:
                assert before["code"] == after["code"], file
                stats["identical_source"] += 1
                continue
            old, new = before["reason"], after["reason"]
            if old.startswith("syntax_error"):
                assert new.startswith("syntax_error")
                stats["syntax"] += 1
                stats["newline"] += "line break" in new
                stats["old_wrapper"] += "@ts-nocheck" in old
                stats["new_wrapper"] += "@ts-nocheck" in new
            elif old == "patch_private_import":
                assert old == new and after["detail"]
                stats["private"] += 1
            else:
                assert old == new
            report.append(
                {
                    "run": run.name,
                    "case": sid,
                    "slot": file.parents[1].name,
                    "turn": file.name[5:7],
                    "old": old,
                    "new": new,
                    "detail": after.get("detail", ""),
                }
            )
    return stats


def audit(out):
    sys.dont_write_bytecode = True
    tasks, _, _, _ = load_blind_case_inputs(CASES)
    run = ROOT / (PREFIX + "reuse01")
    items = list(locations(run, tasks))
    use = [d for d in items if d["type"] == "complement"]
    ops = [d for d in items if d["type"] == "operation"]
    summary = {
        "operations": len(ops),
        "single_candidate": sum(len(d["old_candidates"].split()) == 1 for d in ops),
        "old_same_set": sum(d["original_same_set"] for d in ops),
        "new_suppressed": sum(not d["new_op"] for d in ops),
        "new_changed_operation": sum(
            bool(d["new_op"]) and d["old_op"] != d["new_op"] for d in ops
        ),
        "complements": len(use),
        **{
            key: sum(d[key] for d in use)
            for key in use[0]
            if key.startswith(("old_", "new_"))
        },
    }
    summary["reencoded_slots"] = check_roles(run)
    private = {}
    for sid in CASES:
        task = tasks[sid]
        paths = probe.private_module_paths(task["patch_added_files"], task["issue"])
        if paths:
            e = read_json(run / "plan/cases" / sid / "evidence.json")
            _, text = design_input(task, e)
            assert all(p in text for p in paths)
            private[sid] = paths
    summary["cases_with_module_guidance"] = len(private)
    summary["module_count"] = sum(map(len, private.values()))
    refused = []
    for arm in ("base01", "reuse01"):
        summary[arm] = submissions(ROOT / (PREFIX + arm), tasks, refused)
    out.mkdir(parents=True)
    save(out / "operations.tsv", ops)
    save(out / "uses.tsv", use)
    save(out / "wrapper.tsv", refused)
    write_json(out / "modules.json", private)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    audit(cli.parse_args().out)
