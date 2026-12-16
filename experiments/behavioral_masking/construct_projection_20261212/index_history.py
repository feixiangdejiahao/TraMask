"""Local only. Export exit codes, abstract edit shapes and co-occurrence of public identifiers."""

import argparse
import gzip
import json
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.replay.trajectory import resolve_submission_actions
from eviweave.verification_history import decisions, validation_edits
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    FRAGMENTS,
    ROOT,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
    upstream_pair_file,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    archive = (
        ROOT
        / "results/behavioral_masking/20261120_oracle_cohort_n88_r01/inventory.json"
    )
    sources = {c["case"]: ROOT / c["sources"] for c in read_json(archive)["cases"]}
    trajectories = {
        r["screen_id"]: Path(r["input_directory"])
        for r in read_json(FRAGMENTS / "cases.json")["cases"]
    }
    for sid in sorted(SUITE_PY10 + SUITE_HOLDOUT13 + SUITE_DEV14):
        t = read_json(trajectories[sid] / "trajectory.json")
        actions, _ = resolve_submission_actions(t)
        codes = {
            a["id"]: f"command exit {a['expected']['returncode']}" for a in actions
        }
        steps = [
            (s["step_id"], s.get("reasoning_content") or s["message"])
            for s in t["steps"]
            if s["source"] == "agent"
        ]
        use = read_json(upstream_pair_file(sid, 1))
        # Restrict discussion words to source identifiers and issue vocabulary.
        public = redact(use["issue"] + "\n" + use["submitted_patch"])
        vocab = set(re.findall(r"\b[A-Za-z_][A-Za-z_0-9]{2,47}\b", public))
        vocab = {x for x in vocab if x.lower() != x or "_" in x} | set(
            re.findall(r"\b([a-z]{3,47})\s*[(.:]", public)
        )
        with gzip.open(sources[sid]) as f:
            edits = validation_edits(json.load(f).values())
        write_json(
            out / f"{sid}.json",
            {
                "symbols": decisions(steps, vocab),
                "exit_codes": codes,
                "edits": redact(edits),
            },
        )


if __name__ == "__main__":
    main()
