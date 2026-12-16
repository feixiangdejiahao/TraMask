"""Instruction-only intervention on the frozen field-lifetime cohort."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def main(panel, decisions, prompt, out):
    data = read_json(panel / "inputs.json")
    for sid, case in data["cases"].items():
        before = read_json(decisions / "requests" / sid / "request.json")
        assert before["messages"] == [
            {"role": "system", "content": data["system"]},
            {"role": "user", "content": case["text"]},
        ]
    data["system"] = prompt.read_text().strip()
    out.mkdir()
    write_json(out / "inputs.json", data)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
