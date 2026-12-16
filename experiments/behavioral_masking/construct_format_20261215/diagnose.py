"""Post hoc minimal edits to two frozen scripts. Excluded from generation scores."""

import argparse
from pathlib import Path

from execute import run
from report import BASE, ROOT

from eviweave.artifacts import read_json, write_json


def trial(sid, arm):
    saved = ROOT / f"{BASE}gen_r01/requests" / sid / arm
    mask = read_json(saved / "trial.json")["arm"]
    frozen = read_json(ROOT / f"{BASE}exec_r01" / sid / "frozen.json")
    (record,) = [x for x in frozen if x["arm"] == mask]
    return record


def edit(text, old, new):
    assert text.count(old) == 1
    return text.replace(old, new)


def contrast():
    for arm in ("prose", "delta"):
        base = trial("S034", arm)
        yield {
            **base,
            "arm": arm + "_react",
            "code": "import React from 'react';\n" + base["code"],
        }
    base = trial("S043", "prose")
    construct = "const world = createWorld();"
    fresh = base["code"]
    reset = edit(fresh, construct, "world.reset();")
    reset = edit(reset, "for (const variant of", construct + "\nfor (const variant of")
    for name, code in [("new", fresh), ("reset", reset)]:
        yield {
            **base,
            "arm": name + "_reversed",
            "code": edit(
                code, "['original', 'transferred']", "['transferred', 'original']"
            ),
        }
        if name == "reset":
            yield {**base, "arm": "reset", "code": code}
        yield {
            **base,
            "arm": name + "_positive",
            "code": edit(
                code,
                "const after = query();",
                "world.spawn().add(Likes(alice)); const after = query();",
            ),
        }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir()
    write_json(args.out / "frozen.json", list(contrast()))
    run(args.out, args.out / "run", workers=4)
