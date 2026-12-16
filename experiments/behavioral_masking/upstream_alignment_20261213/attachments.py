"""Paired sampling of Trace with identical ranked evidence, adding existing source spans."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.usage_projection import project_source_excerpts, project_uses
from experiments.behavioral_masking.construct_contrast_20261213.hints import trial
from experiments.behavioral_masking.construct_intervention_20261213.sources import table
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def variants(src):
    pairs = read_json(src / "evidence.json")["pairs"]
    spans = project_source_excerpts(pairs)
    if not spans:
        return None
    original = read_json(src / "trace/request.json")
    text = original["messages"][1]["content"]
    section = redact(project_uses(pairs, {}))
    if text.count(section) != 1:
        raise ValueError(f"{src}: ambiguous pair section")
    extra = "\n\nSOURCE EXCERPTS FROM THESE PAIRS\n" + redact(spans)
    return original, {"body": text, "parts": text.replace(section, section + extra)}


def run(source, out):
    out.mkdir(parents=True)
    cases = {
        p.name: v
        for p in sorted((source / "plan/cases").iterdir())
        if (v := variants(p))
    }
    write_json(
        out / "protocol.json",
        {"cases": list(cases), "source": str(source), "repetitions": 3},
    )
    rows = []
    with ThreadPoolExecutor(12) as pool:
        for repeat in range(1, 4):
            pending = []
            for idx, (sid, (original, texts)) in enumerate(cases.items()):
                for arm in (
                    ["parts", "body"] if (idx + repeat) % 2 else ["body", "parts"]
                ):
                    d = out / str(repeat) / sid / arm
                    future = pool.submit(
                        trial, d, original["messages"][0]["content"], texts[arm]
                    )
                    pending.append((sid, arm, d, future))
            for sid, arm, d, future in pending:
                error = future.result()
                original, texts = cases[sid]
                req = read_json(d / "request.json")
                if req["messages"][1]["content"] != texts[arm]:
                    raise ValueError(f"{d}: wrong material")
                req["messages"][1]["content"] = texts["body"]
                if req != original:
                    raise ValueError(f"{d}: request fields changed")
                row = {"repeat": repeat, "case": sid, "arm": arm, "error": error}
                print(row, flush=True)
                rows.append(row)
    table(out / "requests.tsv", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.source, args.out)
