"""Build the ordered public-symbol index locally, without command or tool output."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.verification_history import ordered_choices
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    FRAGMENTS,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    upstream_pair_file,
)


def index(trajectory, public):
    def clean(text):
        return redact(text).replace("[identity omitted]", "")

    steps = [
        (s["step_id"], clean(s.get("reasoning_content") or s["message"]))
        for s in trajectory["steps"]
        if s["source"] == "agent"
    ]
    return ordered_choices(
        steps, clean(public["issue"]), clean(public["submitted_patch"])
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    paths = {
        r["screen_id"]: Path(r["input_directory"]) / "trajectory.json"
        for r in read_json(FRAGMENTS / "cases.json")["cases"]
    }
    for case in sorted(SUITE_PY10 + SUITE_HOLDOUT13 + SUITE_DEV14):
        text = index(read_json(paths[case]), read_json(upstream_pair_file(case, 1)))
        write_json(args.out / f"{case}.json", {"text": text})


if __name__ == "__main__":
    main()
