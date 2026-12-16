"""Blind replay of general nominations with the November specialist queues held fixed."""

from eviweave.artifacts import read_json
from eviweave.callback_setup_replay import runner_setup_outcomes
from eviweave.execution_input_ports import attach_input_execution
from eviweave.material_combinations import VALIDATION_USE
from eviweave.material_io import material_bytes, pair_identity, read_material_programs
from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from experiments.behavioral_masking.construct_links_20261213.pilot import TOP, archive
from research.v6_host_graft_20261206.case_inputs import (
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
)

CASES = sorted(SUITE_DEV14 + SUITE_HOLDOUT13 + SUITE_PY10)


def nominated(material, attachments, candidates):
    selected = {row[k] for row in candidates for k in "AB"}
    programs = {
        p["id"]: attach_input_execution(p, attachments)
        for p in material
        if p["id"] in selected
    }
    offers, packages, matches = [], {}, {}
    for row in candidates:
        if row["B"] is None:
            continue
        a, b = programs[row["A"]], programs[row["B"]]
        identity = pair_identity(a, b)
        packages[identity] = [a, b]
        matches[identity] = [{"origin": VALIDATION_USE, "relation": row}]
        offers.append(
            {
                "A": a["id"],
                "B": b["id"],
                "origin": VALIDATION_USE,
                "complete_identity": identity,
                "host": [a["path"], a["name"]]
                if a["kind"] in {"formal_test", "repository_test"}
                else [a["id"]],
                "bytes": material_bytes(a) + material_bytes(b),
            }
        )
    return offers, packages, matches


def search(sid, task):
    restored = TOP / sid / "restore/cases" / sid
    authored, repo = read_material_programs(restored)
    sources = archive(restored / "sources.json.gz")
    issue, patch = task["issue"], task["submitted_patch"]
    executions = archive(restored / "observed_executions.json.gz")
    return search_program_pairs(
        authored,
        repo,
        selection="validation_usage",
        budget=10,
        guidance=public_guidance(issue, patch),
        source_effects=source_footprints(sources, patch),
        parameter_relations=source_parameter_model(issue, patch, sources),
        sources=sources,
        submitted_sha=read_json(restored / "submitted_sources.json"),
        source_entry_patch=patch,
        observed_executions=executions,
        callback_setup_outcome=runner_setup_outcomes(
            executions, restored / "original_replay"
        ),
    )


def cost(sid):
    native = TOP / sid / "native/cases" / sid
    summary = read_json(native / "summary.json")
    return summary["domain_and_profiles_seconds"] + summary["views_seconds"]
