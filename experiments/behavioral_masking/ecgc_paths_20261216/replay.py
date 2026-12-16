"""Compare the public manifest entry to a run with frozen recovered inputs."""

import json
import sys
from pathlib import Path
from time import monotonic

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.combination_guidance import rank_manifest
from experiments.behavioral_masking.ecgc_paths_20261216.domain import FLOW


def replay(domain, answers, out, cases):
    out.mkdir()
    config = Path(read(FLOW / "inputs.json")["panel"])
    batch = Path(read(config / "batch.json")["manifests"])
    for sid in cases:
        start = monotonic()
        manifest = Path(read(batch / sid / "timings.json")["manifest"])

        def bind(system, text, sid=sid):
            q = read(answers / sid / "request.json")
            assert [m["content"] for m in q["messages"]] == [system, text]
            return read(answers / sid / "parsed.json")

        result = rank_manifest(manifest, bind)
        summary = {"manifest": str(manifest), "seconds": round(monotonic() - start, 2)}
        for key, file in (
            ("choices", "choices"),
            ("uses", "uses"),
            ("callback_checks", "checks"),
        ):
            saved = read(domain / sid / (file + ".json"))
            eq = json.loads(json.dumps(result[key])) == saved
            summary[key] = eq
            if not eq:
                save(out / sid / (file + ".json"), result[key])
        print(sid, summary, flush=True)
        save(out / sid / "summary.json", summary)


if __name__ == "__main__":
    replay(*map(Path, sys.argv[1:4]), sys.argv[4:])
