"""Freeze the original complete portfolios and the previously unissued slots together."""

import argparse
from datetime import datetime
from pathlib import Path
from shutil import copy2, copytree

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.timing import requests
from experiments.behavioral_masking.construct_projection_20261212.score import CASES


def complete(root, out):
    plan = read_json(root / "gen/plan.json")
    unissued = out / "unissued"
    added = read_json(unissued / "plan.json")
    assert added["ranked"] == plan["ranked"]
    assert (unissued / "program.txt").read_bytes() == (
        root / "gen/program.txt"
    ).read_bytes()
    remaining = added["cases"]
    assert remaining == [
        sid for sid in CASES if not (root / "gen/cases" / sid / "frozen.json").exists()
    ]
    assert not read_json(unissued / "summary.json")["errors"]
    copytree(root / "plan", out / "plan")
    copy2(root / "start.txt", out / "start.txt")
    dest = out / "gen"
    dest.mkdir()
    copy2(root / "gen/program.txt", dest)
    write_json(dest / "plan.json", plan)
    summaries = {}
    for sid in CASES:
        original = root / "gen/cases" / sid
        if sid in remaining:
            assert not (original / "agentic_construct/exec").exists()
        source = unissued / "cases" / sid if sid in remaining else original
        assert read_json(source / "agentic_construct/selection.json") == read_json(
            root / "plan/cases" / sid / "selection.json"
        )
        summaries[sid] = read_json(source / "frozen.json")["slots"]
        assert not list(source.rglob("error.json"))
        copytree(source, dest / "cases" / sid)
    write_json(
        dest / "summary.json", {"cases": summaries, "errors": {}, "elapsed": None}
    )
    write_json(
        out / "completion.json",
        {
            "original": str(root),
            "unissued": remaining,
            "cause": (root / "gen.log").read_text().splitlines()[-1],
            "plan_requests": requests(out / "plan").total(),
            "writer_requests": requests(dest).total(),
            "unparsed_views": [
                str(p.parent.relative_to(out / "plan/cases"))
                for p in sorted((out / "plan/cases").glob("*/*/request.json"))
                if not (p.parent / "parsed.json").exists()
            ],
        },
    )
    (out / "freeze.txt").write_text(datetime.now().astimezone().isoformat() + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    complete(args.root, args.out)
