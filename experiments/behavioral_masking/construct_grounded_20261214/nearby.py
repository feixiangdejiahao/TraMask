"""Check whether an unselected repository test could supply an additional use."""

import argparse
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.grounded_neighbors import neighbors
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_links_20261213.pilot import (
    TOP,
    archive,
    sources,
)
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs


def check(out):
    out.mkdir()
    _, pairs, _, _ = load_blind_case_inputs(CASES)
    results, coverage = [], []
    for sid in CASES:
        records = list(sources(sid, pairs[sid], align_carriers=True))
        allowed = [r for r in records if "input_scope" not in r[1]]
        rows = []
        if allowed:
            root = TOP / sid / "native/cases" / sid
            rows = list(
                neighbors(
                    allowed,
                    archive(root / "program_inventory.json.gz"),
                    archive(root / "sources.json.gz"),
                )
            )
        results.extend({"case": sid, **row} for row in rows)
        coverage.append(
            {
                "case": sid,
                "pairs": len(records),
                "allowed": len(allowed),
                "retrieved": len(rows),
            }
        )
    table(out / "neighbors.tsv", results)
    table(out / "cases.tsv", coverage)
    write_json(
        out / "summary.json",
        {
            "cases": len(coverage),
            "cases_with_neighbor": sum(bool(row["retrieved"]) for row in coverage),
            "pairs_with_neighbor": len(results),
            "allowed_pairs": sum(row["allowed"] for row in coverage),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    check(parser.parse_args().out)
