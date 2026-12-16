"""Report HTTP attempts, token receipts and named observations. No auto-scoring."""

import sys
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.relation_sufficiency_20261213.replay import (
    named_rows,
)


def collect(out, waves):
    out.mkdir()
    records, observations, statuses = [], {}, Counter()
    for wave in waves:
        for f in sorted(wave.rglob("request.json")):
            d = f.parent
            if "run" in d.relative_to(wave).parts:
                continue
            http = read_json(d / "http.json")
            writer = d.parent.parent.name == "requests"
            sid = d.parent.name if writer else d.name
            q = read_json(f)
            assert (
                "reasoning_effort" not in q
                and q["model"] == "huawei/deepseek-v4.1-flash-1017"
            )
            statuses[http["status"]] += 1
            row = {
                "wave": wave.name,
                "id": sid,
                "http": http["status"],
                "seconds": http["seconds"],
                "source": str(d),
            }
            if row["http"] == 200:
                usage = read_json(d / "usage.json")["usage"]
                reasoning = read_json(d / "response.json")["choices"][0]["message"][
                    "reasoning_content"
                ]
                row.update(
                    prompt=usage["prompt_tokens"],
                    reasoning=usage["completion_tokens_details"]["reasoning_tokens"],
                    total=usage["total_tokens"],
                )
                for term in (
                    "ewPoint",
                    "phase",
                    "label",
                    "callback",
                    "promise",
                    "undefined",
                    "stackFrames",
                    "shortcut",
                    "character",
                    "coalesce",
                ):
                    row[term] = reasoning.lower().count(term.lower())
                if writer:
                    [path] = list((d / "run").glob("*/*/*/*/observation.json"))
                    events = read_json(path)
                    trial = {
                        k: named_rows(events[k]["event"]) for k in ("D0", "D", "R")
                    }
                    assert all(r[0] == "ok" for r in trial.values())
                    trial = {k: r[1] for k, r in trial.items()}
                    observations[wave.name + "/" + sid] = trial
                    row["repeat_equal"] = trial["D0"] == trial["D"]
                    row["difference"] = trial["D"] != trial["R"]
            records.append(row)
    fields = list(dict.fromkeys(k for row in records for k in row))
    save(out / "requests.tsv", [{k: row.get(k, "") for k in fields} for row in records])
    write_json(out / "observations.json", observations)
    write_json(out / "http.json", statuses)


if __name__ == "__main__":
    collect(Path(sys.argv[1]), list(map(Path, sys.argv[2:])))
