"""Export only local excerpts from the original authored validation programs."""

import argparse
import gzip
import json
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.check_history import check_history, validation_processes
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from research.v6_host_graft_20261206.case_inputs import (
    ORIGINAL,
    ROOT,
    SUITE_DEV14,
    SUITE_HOLDOUT13,
    SUITE_PY10,
)

_PRIVATE = re.compile(
    r"(?im)^.*(?:\b(?:environ|getenv|process\.env|import\.meta\.env|"
    r"sys\.path|__file__|__version__|access[_-]?key|secret|password|passwd|"
    r"authorization|bearer|api[_-]?key|access[_-]?token|private[_-]?key)\b|"
    r"/(?:home|Users|root|etc|proc)/|\.env\b|\.ssh/|BEGIN .*PRIVATE KEY).*$"
)
_INSPECTION = re.compile(
    r"\b(?:inspect\.|urlopen|subprocess|read_text|write_text|"
    r"readFileSync|writeFileSync|os\.system|execSync|open\s*\(|"
    r"sys\.path|__version__|__file__|os\.environ|process\.env)"
)


def clean(text, *, script):
    if script and _INSPECTION.search(text):
        return ""
    return _PRIVATE.sub("[environment omitted]", redact(text))


def index(directory):
    with gzip.open(directory / "programs.json.gz") as stream:
        programs = json.load(stream)
    with gzip.open(directory / "sources.json.gz") as stream:
        sources = json.load(stream)
    with gzip.open(directory / "observed_executions.json.gz") as stream:
        executions = json.load(stream)
    submitted = read_json(directory / "submitted_sources.json")
    processes = validation_processes(
        programs, executions, directory / "original_replay/runtime/calls"
    )
    return {
        "text": check_history(programs, sources, submitted, processes, clean=clean),
        "processes": processes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True)
    directories = {
        c["case"]: (ROOT / c["sources"]).parent
        for c in read_json(ORIGINAL / "inventory.json")["cases"]
    }
    for case in sorted(SUITE_DEV14 + SUITE_HOLDOUT13 + SUITE_PY10):
        write_json(args.out / f"{case}.json", index(directories[case]))


if __name__ == "__main__":
    main()
