"""Post-selection ablations and project harness substitutions on frozen scripts."""

import argparse
from pathlib import Path
from eviweave.artifacts import read_json, write_json


def intervene(source, edits, out):
    replacements = read_json(edits)
    rows = []
    for item in read_json(source / "frozen.json"):
        sid = item["case"]
        if sid not in replacements:
            continue
        code = item["code"]
        for before, after in replacements[sid]:
            assert code.count(before) == 1, (sid, before)
            code = code.replace(before, after)
        rows.append(dict(item, code=code))
    assert len(rows) == len(replacements)
    out.mkdir()
    write_json(out / "frozen.json", rows)
    write_json(out / "sources.json", dict(source=str(source), edits=str(edits)))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("source", "edits", "out"):
        p.add_argument(key, type=Path)
    intervene(**vars(p.parse_args()))
