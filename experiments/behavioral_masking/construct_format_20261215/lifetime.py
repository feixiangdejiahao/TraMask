"""Hold queries constant and separate world creation order from resetting."""

import argparse
from pathlib import Path

from diagnose import edit, trial
from execute import run

from eviweave.artifacts import write_json


def checks():
    create = "const world = createWorld();"
    base = trial("S043", "prose")
    code = base["code"]
    for name, old, new in (
        ("reset_each", create, create + " world.reset();"),
        ("idle_first", "for (const variant of", "createWorld(); for (const variant of"),
        (
            "destroy",
            "const afterHasPerson = after.includes(person);",
            "const afterHasPerson = after.includes(person); world.destroy();",
        ),
    ):
        yield {**base, "arm": name, "code": edit(code, old, new)}
    base = trial("S042", "card")
    code = base["code"]
    old = "[['original', false], ['transferred', true]]"
    yield {
        **base,
        "arm": "flipped",
        "code": edit(code, old, "[['transferred', true], ['original', false]]"),
    }
    persistent = edit(code, create + "\n        world.init();", "world.reset();")
    persistent = edit(
        persistent, "const run = (input,", create + " world.init(); const run = (input,"
    )
    yield {**base, "arm": "reset", "code": persistent}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    args = p.parse_args()
    args.out.mkdir()
    write_json(args.out / "frozen.json", list(checks()))
    run(args.out, args.out / "run", workers=4)
