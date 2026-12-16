"""Run one serial field-path decision per eligible client, on submitted evidence only."""

import json
import sys
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from eviweave.reentry_contrast import bind_reentry


def main(panel, sources, field, instructions, out):
    cases = read_json(panel / "inputs.json")["cases"]
    with_source = read_json(sources / "inputs.json")["cases"]
    cohort = read_json(field / "cohort.json")
    system = instructions.read_text().strip()
    out.mkdir()
    choices = {}
    for sid, case in cases.items():
        paths = {f"F{i}": v for i, v in enumerate(cohort[sid]["paths"], 1)}
        prompt = (
            with_source[sid]["text"]
            + "\n\nPOSSIBLE FIELD PATHS\n"
            + json.dumps(paths, indent=2)
        )
        folder = out / "requests" / sid
        try:
            reply = llm.complete(
                system,
                prompt,
                folder,
                root=Path.cwd(),
                model=llm.XMCP_FLASH,
                timeout=600,
            )
        except httpx.HTTPError as exc:
            decision = {"invalid": type(exc).__name__}
        else:
            decision = bind_reentry(case, paths, reply)
        choices[sid] = decision
        write_json(folder / "decision.json", decision)
    write_json(out / "choices.json", choices)


if __name__ == "__main__":
    main(*map(Path, sys.argv[1:]))
