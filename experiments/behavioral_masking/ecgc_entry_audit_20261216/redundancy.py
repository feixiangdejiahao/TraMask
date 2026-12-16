"""Reproduce instruction overlaps, import-resolution divergence in frozen data."""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from textwrap import indent

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_entry_audit_20261216.measure import PANEL
from tests.path_fixtures import proposals


def instruction(row):
    fields = (
        "at",
        "kind",
        "slot",
        "edit",
        "decision",
        "window",
        "conditions",
        "requirements",
        "source_proof",
    )
    variant = re.sub(r"as in [UX]\d+ L\d+ byte column \d+\.", "", row["variant"])
    return (
        row["host"],
        row["keep"],
        row["control"],
        variant,
        row["read"],
        json.dumps([row["path"][k] for k in fields], sort_keys=True),
    )


def overlaps():
    cases = read_json(PANEL / "summary.json")
    for file in ("program", "choices"):
        result = []
        total = 0
        for sid in sorted(cases):
            groups = defaultdict(list)
            rows = read_json(PANEL / sid / (file + ".json"))
            total += len(rows)
            for i, row in enumerate(rows, 1):
                groups[instruction(row)].append(i)
            for ids in groups.values():
                if len(ids) > 1:
                    result.append(
                        {
                            "key": sid,
                            "positions": ids,
                            "donors": [rows[i - 1]["donor"] for i in ids],
                        }
                    )
        extra = sum(len(g["positions"]) - 1 for g in result)
        print(file, total, len(result), extra)
        yield file, {"total": total, "extra": extra, "groups": result}


def indentation():
    result = {}
    for margin in ("", "    "):

        def wrap(body, margin=margin):
            return indent(
                "def test(self):\n" + indent("from pkg import build\n" + body, "    "),
                margin,
            )

        host = wrap('obj = build("x", extra=True)\nv = submit(obj)\nprint(v.name)\n')
        donor = wrap('obj = build("x")\n')
        issues = []
        rows = proposals(
            host,
            donor,
            suffix="py",
            issues=issues,
            sources=[("/app/pkg.py", b"def build(key, extra=False): return key")],
        )
        result[len(margin)] = {
            "host": host,
            "donor": donor,
            "issues": issues,
            "rows": rows,
        }
        print("indent", len(margin), len(rows), issues)
    return result


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir()
    write_json(dest / "duplicates.json", dict(overlaps()))
    write_json(dest / "indentation.json", indentation())
