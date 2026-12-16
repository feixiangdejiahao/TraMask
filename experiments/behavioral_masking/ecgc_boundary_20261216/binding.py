"""Offline counterfactual on manually reviewed whole arguments only, never used in production."""

import copy
import re
import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)


def compact(text):
    # Compare this batch's manually inspected operands. Preserve all characters
    # inside the original quoted literals. This is not a language equivalence test.
    tokens = re.findall(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`[^`]*`|[^\s]""", text)
    return [
        x
        for i, x in enumerate(tokens)
        if not (x == "," and tokens[i + 1] in ("}", "]"))
    ]


def one(root, k, out):
    (path,) = [
        p
        for p in [root / "first" / k, root / "serial" / k]
        if (p / "parsed.json").exists()
    ]
    args, manifest, obs = inputs(k, True)
    req = read_json(path / "request.json")
    answer = read_json(path / "parsed.json")
    changed = copy.deepcopy(answer)
    changes = []
    for v in read_rows(root / "online/binding.tsv"):
        if (
            v["key"] == k
            and v["invalid"]
            and compact(v["original"]) == compact(v["copied"])
        ):
            pos = int(v["proposal"])
            c = changed["selected"][pos - 1]
            assert c["delta"]["before"] == v["copied"]
            c["delta"]["before"] = v["original"]
            changes.append(pos)

    def replay(reply):
        def ask(system, text):
            assert [m["content"] for m in req["messages"]] == [system, text]
            return copy.deepcopy(reply)

        return select(
            *args,
            observed=obs,
            issues=[],
            callback_check=CallbackCheck(manifest),
            ask=ask,
        )

    baseline = read_json(root / "huawei" / k / "choices.json")
    # The pre-fix run is frozen. The current binder should reproduce the
    # manually restored answers directly from the original model response.
    new = replay(answer)
    assert new == replay(changed)
    write_json(out / k / "verbatim.json", new)
    return dict(
        key=k,
        proposals=len(answer["selected"]),
        replaced=changes,
        original=sum("invalid" not in v for v in baseline),
        counterfactual=sum("invalid" not in v for v in new),
    )


if __name__ == "__main__":
    root, out = map(Path, sys.argv[1:])
    out.mkdir()
    save(
        out / "summary.tsv",
        [one(root, k, out) for k in read_json(root / "huawei/summary.json")],
    )
