"""Run one unchanged Grounded planning request over an existing submission and selection."""

import argparse
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.context_material import load_grounded_evidence
from eviweave.grounded import design_input, experiments
from eviweave.llm import complete
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TASKS,
    cases,
)


def inputs(case, search):
    task = {
        "issue": (TASKS / case["task"] / "instruction.md").read_text(),
        "submitted_patch": Path(case["patch"]).read_bytes().decode(),
    }
    folder = search / case["model"] / case["trial"]
    evidence = load_grounded_evidence(folder, task["issue"])
    return task, evidence


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("search", type=Path)
    cli.add_argument("trial")
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    (case,) = [c for c in cases() if c["trial"] == args.trial]
    task, evidence = inputs(case, args.search)
    args.out.mkdir(parents=True)
    reply = complete(
        *design_input(task, evidence),
        args.out,
        root=Path.cwd(),
        model="ds/deepseek-flash",
    )
    write_json(args.out / "plans.json", experiments(reply, evidence))
