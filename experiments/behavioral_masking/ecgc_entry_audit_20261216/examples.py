"""Executable counterexamples to cross-producer agreement and activation claims."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.path_selection import _partition, select
from experiments.behavioral_masking.ecgc_entry_audit_20261216.measure import PANEL
from tests.path_fixtures import call_sites, proposals
from tests.test_checkpoint_reach import measured
from tests.test_path_reach import GUARDED, NORMAL, STREAM


def sample(host, donor, sources):
    uses = [
        {
            "label": k,
            "id": k,
            "kind": "direct_script",
            "text": src,
            "path": "/app/demo.py",
        }
        for k, src in (("U1", host), ("X1", donor))
    ]
    workspace = {"indices": [0], "neighbors": [1], "uses": uses}
    study = {}
    rows = select(
        workspace,
        uses,
        call_sites(uses),
        [],
        "accept process",
        sources,
        observed={},
        study=study,
        issues=[],
    )
    return {
        "uses": uses,
        "raw": study["raw"],
        "pool": len(study["program"]),
        "locked": [c["rank"] for c in _partition(rows)[0]],
        "selected": rows,
    }


def examples(output):
    output.mkdir()
    js = {}
    host = "r=process(True, False)\nprint(r.value)"
    js["duplicates"] = sample(host, "process(True, True)\nprocess(False, True)", [])
    header = "from pkg.policy import accept\n"
    use = "r=accept(True,False)\nprint(r)"
    donor = header + "r=accept(False,True)\nprint(r)"
    source = [
        ("/app/pkg/policy.py", b"def accept(x,y):\n    return 2 if x and y else 0")
    ]
    js["two_generators"] = sample(header + use, donor, source)
    js["dead_branch"] = sample(
        header + "if False:\n    " + use.replace("\n", "\n    "), donor, source
    )
    for k, d in js.items():
        write_json(output / (k + ".json"), d)
        print(k, d["raw"], d["pool"], d["locked"])
        for c in d["selected"]:
            p = c["path"]
            print(
                c["rank"],
                p["kind"],
                p["edit"],
                p["decision"]["consumed_at"],
                c["keep"][:166],
            )

    date_path = read_json(PANEL / "e58e5ec70d9803f0/choices.json")[0]["path"]
    dates = """
from datetime import datetime
from dateutil.rrule import YEARLY, TU, rrule

def observe(changed, point):
    count = 5 if changed else 2
    point("input", None, count)
    seq = point.run("operation", None, lambda: point.call(None, rrule, YEARLY, count=count, byweekday=TU, dtstart=datetime(1997, 9, 2, 9, 0)))
    return point.run("read", None, lambda: [d.isoformat() for d in seq])
"""
    stream_path = next(
        row["path"]
        for row in proposals(NORMAL, GUARDED, suffix="py")
        if row["path"]["slot"] == "exit_read"
    )
    skipped = STREAM.replace(
        "return list(point.items(owner, point.invoke(owner, 'parse'), 'returned'))",
        "idle = point.invoke(owner, 'parse')\n        return list(point.items(owner, owner.data, 'returned'))",
    )
    for key, path, body in [
        ("correct_count", date_path, dates),
        ("wrong_count", date_path, dates.replace("5 if changed", "3 if changed")),
        ("same_count", date_path, dates.replace("count=count", "count=2")),
        (
            "ignored_result",
            date_path,
            dates.replace("[d.isoformat() for d in seq]", "None"),
        ),
        ("correct_stream", stream_path, STREAM),
        ("skipped_parser", stream_path, skipped),
    ]:
        trace = measured(path, body)
        write_json(
            output / (key + ".json"), {"path": path, "body": body, "trace": trace}
        )
        print(key, trace["reached"], trace["issues"])


if __name__ == "__main__":
    examples(Path(sys.argv[1]))
