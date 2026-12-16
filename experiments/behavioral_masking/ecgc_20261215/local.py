"""Isolate the same fixed construction request for offline model replication."""

import argparse
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.ecgc_20261215.author import inputs


def prepare(panel, semantic, selection, out):
    out.mkdir()
    mapping = {}
    for (sid, rank), (system, text, dest, cmd) in inputs(panel, semantic, selection):
        request = system + "\n\n" + text
        key = sha256(request.encode()).hexdigest()[:9]
        folder = out / key
        folder.mkdir()
        (folder / "input.txt").write_text(request)
        mapping[key] = {"case": sid, "rank": rank, "dest": dest, "command": cmd}
    write_json(
        out / "batch.json",
        {
            "panel": str(panel),
            "semantic": str(semantic),
            "selection": str(selection),
            "mapping": mapping,
        },
    )


def collect(source, out):
    out.mkdir()
    rows = []
    for key, trial in read_json(source / "batch.json")["mapping"].items():
        reply = read_json(source / key / "program.json")
        item = {
            "case": trial["case"],
            "rank": trial["rank"],
            "repeat": 1,
            "arm": "guided",
        }
        result = wrap_stage3_atomic_test(
            reply, slot_dest=trial["dest"], slot_cmd=trial["command"]
        )
        if result["ok"]:
            rows.append(dict(item, code=result.pop("code")))
        write_json(out / key / "trial.json", {**item, **result})
        print(key, trial["case"], result.get("reason", "ok"))
    write_json(out / "frozen.json", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    cmds = parser.add_subparsers(dest="operation", required=True)
    for fn, names in (
        (prepare, ("panel", "semantic", "selection", "out")),
        (collect, ("source", "out")),
    ):
        cmd = cmds.add_parser(fn.__name__)
        for name in names:
            cmd.add_argument(name, type=Path)
    args = vars(parser.parse_args())
    op = args.pop("operation")
    if op == "prepare":
        prepare(**args)
    else:
        collect(**args)
