"""Replay the audit counterexamples against the current obligations and observation form."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from tests.test_checkpoint_reach import measured


def compare(panel, examples, out):
    out.mkdir()
    path = read_json(panel / "e58e5ec70d9803f0/choices.json")[0]["path"]
    assert path["whole_result"] and path["slot"] == "count"
    for name in ("correct_count", "same_count", "wrong_count", "ignored_result"):
        case = read_json(examples / f"{name}.json")
        assert case["path"]["edit"] == path["edit"]
        expr = "[d.isoformat() for d in seq]"
        body = case["body"].replace(expr, "list(seq)")
        if name == "correct_count":
            strict = measured(path, case["body"])
            write_json(out / "transformed.json", strict)
            assert "original:unread_result" in strict["issues"]
        trace = measured(path, body)
        write_json(out / f"{name}.json", {"path": path, "body": body, "trace": trace})
        print(name, trace["reached"], trace["issues"])
        assert trace["reached"] == (name == "correct_count")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("panel", "examples", "out"):
        parser.add_argument(arg, type=Path)
    compare(**vars(parser.parse_args()))
