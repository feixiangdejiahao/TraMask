"""Reproject the 37 frozen selections and reclassify their existing raw receipts."""

import argparse
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.execution import BaseRepoReader
from eviweave.grounded import trajectory_material
from eviweave.grounded_uses import uses
from eviweave.probe import reported_row_phases, select_probe_event
from eviweave.usage_projection import project_imports
from experiments.behavioral_masking.construct_cross_20261213.inputs import (
    combination_inputs,
)
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.observation_ranking_20261214.evaluate import save
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs
from research.v6_host_graft_20261206.exp_runtime import read_slot_result

ROOT = Path("results/behavioral_masking")
RUN = ROOT / "20261214_construct_binding_r05_receipts_r01"
MATERIALS = ROOT / "20261214_construct_binding_materials_r01"


def receipts(sid):
    gen = RUN / "gen/cases" / sid
    for probe in read_json(gen / "frozen.json")["probes"]:
        slot = gen / "agentic_construct/exec" / probe["exec_dir"]
        (attempt,) = read_json(slot.parent.parent / "discovered_context.json")[
            "probe_attempts"
        ]
        rank = probe["construct_rank"]
        folder = RUN / "eval/cases" / sid / f"{rank:02d}"
        replay = read_json(folder / "observation.json")
        if replay["source_candidate_id"] != probe["candidate_id"]:
            raise ValueError(f"{sid} replay belongs to a different slot")
        record = {"case": sid, "slot": probe["slot_rank"], "rank": rank}
        for arm, directory, saved, original in (
            (
                "D0",
                slot / "native_delivered",
                probe["delivered_graft_ev"],
                attempt["align_status"],
            ),
            (
                "D",
                folder / "native_delivered",
                replay["delivered_graft_ev"],
                replay["delivered_status"],
            ),
            (
                "R",
                folder / "native_reference",
                replay["reference_graft_ev"],
                replay["ref_status"],
            ),
        ):
            native = read_slot_result(read_json(directory / "result.json"))
            event, status, _ = select_probe_event(native)
            if event != saved:
                raise ValueError(f"{arm} event changed in {directory}")
            phases = reported_row_phases(event)
            record[arm + "_old"] = original
            record[arm] = status
            record[arm + "_phases"] = " ".join(phases)
        yield record


HOST = re.compile(
    r"^Host (P\d+\.[AB] L\d+) .*?<- donor (P\d+\.[AB] L\d+)", re.MULTILINE
)


def static_links(sid, prior, current):
    origins = {}
    if "input_scope" not in current:
        origins = {
            p["rank"]: p["origin"] for p in read_json(MATERIALS / sid / "choices.json")
        }
    for pair in current["pairs"]:
        rank = pair["rank"]
        key = str(rank)
        old = redact(prior["relations"].get(key, ""))
        new = redact(current["relations"].get(key, ""))
        yield {
            "case": sid,
            "rank": rank,
            "origin": origins[rank] if origins else "restricted",
            "A": redact(pair["A"]["name"]),
            "B": redact(pair["B"]["name"]),
            "changed": int(old != new),
            "changed_endpoints": int(HOST.findall(old) != HOST.findall(new)),
            "hosts_before": old.count("Host P"),
            "hosts_after": new.count("Host P"),
            "relation": new,
        }


def project(plan):
    cases = plan["cases"]
    with BaseRepoReader() as reader:
        tasks, pairs, delivered, bases = load_blind_case_inputs(
            cases, repo_reader=reader
        )

        def one(sid):
            folder = RUN / "plan/cases" / sid
            if (
                read_json(folder / "checkpoint.json")
                != delivered[sid]["__delivered_slot__"]["checkpoint"]
            ):
                raise ValueError(f"{sid}: changed delivered tree")
            task = tasks[sid]
            prior = read_json(folder / "evidence.json")
            sent = read_json(folder / "design/request.json")["messages"][1]["content"]
            if (
                redact(uses(prior["pairs"], prior["relations"], inline_links=True))
                not in sent
            ):
                raise ValueError(f"{sid}: cannot locate ranked uses in request")
            new = combination_inputs(
                sid,
                task["issue"],
                pairs[sid],
                Path(plan["checks"]),
                MATERIALS,
                "grounded_suite",
            )
            if any(new[k] != prior[k] for k in ("pairs", "changes", "check_blocks")):
                raise ValueError(f"{sid}: changed sources, controls or edits")
            dest = task["destination"]
            base = bases[sid]["__base_slot__"]["checkpoint"]
            paths = reader.paths_at(image_id=base["image_id"], head=base["head"])
            before = project_imports(dest, paths, trajectory_material(task, prior))
            if redact(f"TEST FILE {dest}\n\n" + before[:4800]) not in sent:
                raise ValueError(f"{sid}: import source does not match original")
            material = trajectory_material(task, new)
            after = project_imports(dest, paths, material, budget=4800)
            mappings = project_imports(dest, paths, material).splitlines()
            if len(after) > 4800 or not set(after.splitlines()).issubset(mappings):
                raise ValueError(f"{sid}: incomplete mapping")
            result = {
                "case": sid,
                "broken_before": int(
                    len(before) > 4800 and before[4799] != "\n" and before[4800] != "\n"
                ),
                "after_chars": len(after),
                "after_complete_mappings": max(0, len(after.splitlines()) - 1),
            }
            return result, list(static_links(sid, prior, new))

        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(one, cases))


def main(out):
    plan = read_json(RUN / "plan/plan.json")
    rows = [r for sid in plan["cases"] for r in receipts(sid)]
    checks = project(plan)
    links = [p for _, group in checks for p in group]
    paths = [r for r, _ in checks]
    summary = {
        "programs": len(rows),
        "classification": {a: Counter(r[a] for r in rows) for a in ("D0", "D", "R")},
        "previous": {a: Counter(r[a + "_old"] for r in rows) for a in ("D0", "D", "R")},
        "any_changed": sorted(
            {r["case"] for r in rows for a in ("D0", "D", "R") if r[a + "_old"] != r[a]}
        ),
        "broken_paths_before": [r["case"] for r in paths if r["broken_before"]],
        "checked_path_lists": len(paths),
        "with_mappings": sum(p["after_complete_mappings"] > 0 for p in paths),
        "pairs": len(links),
        "changed_links": sum(p["changed"] for p in links),
        "visible_host_pairs": sum(p["hosts_after"] > 0 for p in links),
        "visible_hosts": sum(p["hosts_after"] for p in links),
        "changed_host_endpoints": [
            (p["case"], p["rank"])
            for p in links
            if p["changed_endpoints"] or p["hosts_before"] != p["hosts_after"]
        ],
    }
    out.mkdir(parents=True)
    save(out / "receipts.tsv", rows)
    save(out / "paths.tsv", paths)
    save(out / "links.tsv", links)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    main(parser.parse_args().out)
