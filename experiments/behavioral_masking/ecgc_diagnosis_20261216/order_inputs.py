"""Compare host-local setting recovery with cross-use closed records, offline."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.consumer_paths import _observation, _option_calls
from eviweave.material_behavior import original_coordinates
from eviweave.role_alignment import syntax_key
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def records(index):
    _, groups = _option_calls(index)
    for api, entries in groups.items():
        for at, (fields, _) in entries.items():
            label = at[0]
            span = index.calls[at]["range"]
            origin = original_coordinates(
                index.programs[index.ids[label]]["ranges"], span
            )
            if origin["status"] == "one_original_interval":
                yield {
                    "label": label,
                    "path": index.uses[label]["path"],
                    "api": api,
                    "span": origin["source_ranges"][0],
                    "text": index.text(label, span),
                    "fields": fields,
                }


def analyze(key, ext):
    (ws, programs, sites, prior, issue, _), _, obs = inputs(key, ext)
    index = Uses(ws, programs, sites, prior, issue, obs, syntax_key=syntax_key)
    rows = list(records(index))
    for a, b, link in index.orders:
        receipt = link["receipt"]["host"]
        p = programs[index.ids[a]]
        calls = sites[index.ids[a]]["sites"]
        read = _observation(p, calls, receipt["read"], index.roots[a])
        matched = [
            r
            for r in rows
            if r["label"] == a and r["span"] == list(receipt["transition_range"])
        ]
        alternatives = []
        for base in matched:
            for row in rows:
                if (
                    row["api"] != base["api"]
                    or row["fields"].keys() != base["fields"].keys()
                ):
                    continue
                diff = [k for k, v in row["fields"].items() if base["fields"][k] != v]
                if len(diff) == 1:
                    alternatives.append({"field": diff[0], "source": row})
        yield {
            "key": key,
            "host": a,
            "order_source": b,
            "local": [r for r in alternatives if r["source"]["label"] == a],
            "read": read.text.decode() if read is not None else None,
            "base": matched,
            "alternatives": alternatives,
        }


if __name__ == "__main__":
    panel, out = map(Path, sys.argv[1:])
    out.mkdir()
    data = [
        finding
        for key, stats in read_json(panel / "summary.json").items()
        for finding in analyze(key, stats["external"])
    ]
    write_json(out / "settings.json", data)
