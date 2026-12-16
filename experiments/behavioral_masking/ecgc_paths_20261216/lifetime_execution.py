"""Controlled diagnostic on two distinct implementations and a reference.

An external catalog has no matching Docker receipt. Copy its two changed
modules into a separate source tree in the development container for a
source-level check. Never count that as an external native replay.
"""

import json
import sys
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.execution import run_in_checkpoint
from experiments.behavioral_masking.ecgc_paths_20261216.domain import inputs
from research.v6_host_graft_20261206.case_inputs import (
    load_evaluation_context,
    slot_for,
)


def main(out):
    out.mkdir()
    history, _ = load_evaluation_context()
    fixture = Path(__file__).with_name("lifetime_probe.ts")
    code = fixture.read_text()
    external = "5d89284e1ac22af2"
    base = Path("/app/packages/core")
    submitted = dict(inputs("S014", False)[0][-1])
    alternate = dict(inputs(external, True)[0][-1])
    summary = {}
    for key in ("D0", "D", "R", "external_source"):
        slot = slot_for("S014", "reference" if key == "R" else "delivered", history)
        program = code
        extra = []
        build = []
        folder = out / key
        folder.mkdir()
        owner = base / "src/prompts/autocomplete.ts"
        if key == "external_source":
            for path, raw in alternate.items():
                if path.startswith(str(base / "src") + "/"):
                    if "/prompts/" in path:
                        local = folder / Path(path).name
                        local.write_bytes(raw)
                        extra.append((local, path.replace("/src/", "/projection/")))
                    else:
                        assert submitted[path] == raw
            build = [
                "cp -r src/utils projection/utils && cp src/types.ts projection/types.ts"
            ]
            program = code.replace("../../src/", "../../projection/")
            owner = base / "projection/prompts/autocomplete.ts"
        test = folder / "probe.ts"
        test.write_text(program)
        result = run_in_checkpoint(
            slot["checkpoint"],
            slot["command"],
            folder / "native",
            workdir=slot["workdir"],
            env=slot["env"],
            timeout=slot["timeout"],
            build_commands=build,
            source_paths=[str(owner)],
            files=[(test, slot["files"][0]["destination"]), *extra],
        )
        rows = []
        if result["execution"]:
            raw = Path(result["execution"]["output"]).read_text()
            for line in raw.splitlines():
                if line.startswith("LIFETIME "):
                    rows.append(json.loads(line.removeprefix("LIFETIME ")))
        record = {"status": result["status"], "rows": rows}
        if result["execution"]:
            record["returncode"] = result["execution"]["returncode"]
            if record["returncode"] == 0:
                assert len(rows) == 7
        summary[key] = record
        if key != "R":
            src = alternate if key == "external_source" else submitted
            digest = sha256(src[str(base / "src/prompts/autocomplete.ts")]).hexdigest()
            assert digest == result["sources"]["before"][str(owner)]["sha256"]
        print(key, result["status"], len(rows), [r["reentry"] for r in rows])
    write_json(out / "observations.json", summary)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
