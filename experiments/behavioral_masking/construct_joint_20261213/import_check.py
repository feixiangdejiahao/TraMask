"""Replay the local import check against frozen D0 programs and native diagnostics."""

import argparse
import csv
from pathlib import Path

from eviweave.agentic_construct import split_prod_patch_by_file
from eviweave.artifacts import read_json, write_json
from eviweave.execution import BaseRepoReader
from eviweave.usage_projection import check_module_imports
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs


def inspect(root, reader):
    cases = read_json(root / "gen/plan.json")["cases"]
    tasks, _, slots, _ = load_blind_case_inputs(cases, repo_reader=reader)
    with (root / "imports/imports.tsv").open() as file:
        diagnostics = {
            row["probe"]: row["diagnostic"]
            for row in csv.DictReader(file, delimiter="\t")
        }
    detected = {}
    examined = 0
    for case in cases:
        slot = slots[case]["__delivered_slot__"]
        changed = dict(split_prod_patch_by_file(tasks[case]["submitted_patch"]))
        cp = slot["checkpoint"]
        assert cp == read_json(root / "plan/cases" / case / "checkpoint.json")
        folder = root / "gen/cases" / case / "agentic_construct/exec"
        for probe in sorted(folder.glob("slot_*/exec/*/probe_run.txt")):
            examined += 1
            error = check_module_imports(
                slot["files"][0]["destination"],
                probe.read_text(),
                lambda path, cp=cp: reader.read_blob_at(**cp, rel_path=path),
                changed,
            )
            if error:
                detected[str(probe)] = error
    assert examined == read_json(root / "score/budget.json")["native_attempts"]
    return {
        "examined": examined,
        "native_diagnostics": diagnostics,
        "static_diagnostics": detected,
        "native_only": sorted(diagnostics.keys() - detected.keys()),
        "static_only": sorted(detected.keys() - diagnostics.keys()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    with BaseRepoReader() as reader:
        reports = {root.name: inspect(root, reader) for root in args.runs}
    write_json(args.out / "summary.json", reports)


if __name__ == "__main__":
    main()
