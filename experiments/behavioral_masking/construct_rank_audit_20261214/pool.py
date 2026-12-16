"""Locate omitted examples in the native control ordering of persistent misses."""

import argparse
import inspect
import math
import sys
from pathlib import Path

from eviweave.artifacts import read_json
from eviweave.material_io import read_material_programs
from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.uniform_material_selection import rank_uniform_materials
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import TOP, archive


def replay(sid, comparisons, diversity):
    restored = TOP / sid / "restore/cases" / sid
    native = TOP / sid / "native/cases" / sid
    authored, repo = read_material_programs(restored)
    sources = archive(restored / "sources.json.gz")
    doc = read_json(
        TOP.parents[2]
        / "20261120_oracle_cohort_n88_r01/model_inputs"
        / sid
        / "rank_01.json"
    )
    issue, patch = doc["issue"], doc["submitted_patch"]
    # The first uniform ranking is the control view. Its intermediate cell sets
    # are not returned. Observe them read-only without replacing the ranker.
    control = {}
    parameters = {}
    previous = sys.getprofile()

    def capture(frame, event, value):
        if frame.f_code is not rank_uniform_materials.__code__:
            return
        if event == "call":
            values = frame.f_locals
            parameters.update(
                {
                    k: values[k]
                    for k in inspect.signature(rank_uniform_materials).parameters
                }
            )
        if event == "return":
            for key in ("candidates", "candidate_cells", "programs"):
                control[key] = frame.f_locals[key]
            sys.setprofile(previous)

    sys.setprofile(capture)
    try:
        result = search_program_pairs(
            authored,
            repo,
            selection="validation_usage",
            budget=500,
            guidance=public_guidance(issue, patch),
            source_effects=source_footprints(sources, patch),
            parameter_relations=source_parameter_model(issue, patch, sources),
            sources=sources,
            submitted_sha=read_json(restored / "submitted_sources.json"),
            source_entry_patch=patch,
            observed_executions=archive(restored / "observed_executions.json.gz"),
        )
    finally:
        sys.setprofile(previous)
    order = result["validation_use_views"]["control"]
    original = archive(native / "control_ranking.json.gz")
    for old, row in zip(original, order[:10], strict=True):
        if (old["A"], old["B"]) != (row["A"], row["B"]) or not math.isclose(
            old["marginal_gain"], row["marginal_gain"], abs_tol=1e-12, rel_tol=0
        ):
            raise ValueError(f"{sid} changed control ordering or marginal gains")
    summary = read_json(native / "summary.json")
    if summary["qualified_pairs"] != result["uniform_selection"]["qualified_pairs"]:
        raise ValueError(f"{sid} changed domain size")
    programs = {p["id"]: p for p in result["programs"]}
    ids = [p["id"] for p in control["programs"]]
    cells = {
        (ids[c["a"]], ids[c["b"]]): set(mask)
        for c, mask in zip(
            control["candidates"], control["candidate_cells"], strict=True
        )
        if c["b"] is not None
    }
    if len(cells) != summary["views"]["control"]["selection"]["candidate_AB"]:
        raise ValueError(f"{sid} changed control candidates")
    for variant in ("control", "program", "relations"):
        config = {**parameters, "budget": 10}
        if variant != "control":
            config.update(reuse_agent=False, agent_diversity_unit=variant)
        reranked = rank_uniform_materials(**config)
        for rank, row in enumerate(reranked["choices"], 1):
            a = ids[row["a"]]
            b = ids[row["b"]] if row["b"] is not None else None
            if variant == "control" and (a, b) != (
                original[rank - 1]["A"],
                original[rank - 1]["B"],
            ):
                raise ValueError(f"{sid} control replay mismatch")
            diversity.append(
                {
                    "case": sid,
                    "variant": variant,
                    "rank": rank,
                    "A": a,
                    "B": b,
                    "A_name": programs[a]["name"],
                    "B_name": programs[b]["name"] if b else "",
                }
            )
    choices = read_json(TOP / sid / "portfolio/cases" / sid / "choices.json")
    for selected in choices:
        a, b = selected["A"], selected["B"]
        if (a, b) not in cells:
            continue
        original_cells = cells[a, b]
        for (host, other), alternative in cells.items():
            if host == a and b != other:
                comparisons.append(
                    {
                        "case": sid,
                        "selected_P": selected["rank"],
                        "A": a,
                        "original_B": b,
                        "alternative_B": other,
                        "alternative_path": programs[other]["path"],
                        "added": len(alternative - original_cells),
                        "removed": len(original_cells - alternative),
                    }
                )
    for item in order:
        yield {
            "case": sid,
            "qualified": summary["qualified_pairs"],
            "control_rank": item["rank"],
            "gain": item["marginal_gain"],
            **{k: item[k] for k in ("A", "B")},
            **{
                k + "_name": programs[item[k]]["name"] if item[k] else ""
                for k in ("A", "B")
            },
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("cases", nargs="+")
    args = parser.parse_args()
    comparisons, diversity = [], []
    args.out.mkdir(exist_ok=False)
    table(
        args.out / "control.tsv",
        [r for case in args.cases for r in replay(case, comparisons, diversity)],
    )
    table(args.out / "substitutions.tsv", comparisons)
    table(args.out / "diversity.tsv", diversity)
