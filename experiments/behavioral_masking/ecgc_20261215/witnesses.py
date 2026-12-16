"""Link the manual witnesses to exactly matching author inputs and native runs."""

import argparse
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_20261215.author import inputs
from experiments.behavioral_masking.ecgc_20261215.evaluate import table


def index(panel, ranking, selection, out, batches):
    candidates = {}
    for request, execution in batches:
        for key, source in read_json(request / "batch.json")["mapping"].items():
            item = source["case"], source["rank"], key
            assert item not in candidates, item
            candidates[item] = (
                request / key,
                execution
                / source["case"]
                / f"P{source['rank']}"
                / "1/guided/observation.json",
            )

    out.mkdir()
    rows = []
    for (sid, rank), (system, evidence, _, _) in inputs(panel, ranking, selection):
        text = (system + "\n\n" + evidence).encode()
        key = sha256(text).hexdigest()[:9]
        request, path = candidates[sid, rank, key]
        assert (request / "input.txt").read_bytes() == text
        observation = read_json(path)
        status = {arm: observation[arm]["status"] for arm in ("D0", "D", "R")}
        rows.append(
            dict(
                sid=sid,
                rank=rank,
                request=str(request),
                observation=str(path),
                raw_repeat_equal=observation["D0"]["event"]
                == observation["D"]["event"],
                **status,
            )
        )
    table(out / "witnesses.tsv", rows)
    summary = {
        "ranking": str(ranking),
        "selection": str(selection),
        "matching_inputs": len(rows),
        "distinct_cases": len({r["sid"] for r in rows}),
        "raw_repeat_equal": sum(r["raw_repeat_equal"] for r in rows),
        "native_ok": sum(all(r[k] == "ok" for k in ("D0", "D", "R")) for r in rows),
    }
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("panel", "ranking", "selection", "out"):
        p.add_argument(key, type=Path)
    p.add_argument(
        "--batch", dest="batches", type=Path, action="append", nargs=2, required=True
    )
    index(**vars(p.parse_args()))
