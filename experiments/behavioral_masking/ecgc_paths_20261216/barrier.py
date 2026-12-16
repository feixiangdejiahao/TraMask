"""Hold the first binding decision fixed while changing the completion precondition."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from eviweave.artifacts import write_json as save
from eviweave.reentry_contrast import resolve_reentry
from experiments.behavioral_masking.ecgc_paths_20261216.writers import prepare


def compare(base, answers, paths, out, sid):
    out.mkdir()
    decision = answers / sid
    request = read(paths / sid / "request.json")
    assert [m["content"] for m in read(decision / "request.json")["messages"]] == [
        request["system"],
        request["text"],
    ]
    selected = read(base / sid / "choices.json")
    last = selected[-1]
    alternative = resolve_reentry(
        read(paths / sid / "case.json"), request, read(decision / "parsed.json")
    )
    for key in ("host", "donor", "control", "read", "keep"):
        assert last[key] == alternative[key]
    assert last["variant"] != alternative["variant"]
    panel = out / "panel"
    save(panel / sid / "uses.json", read(base / sid / "uses.json"))
    save(
        panel / sid / "choices.json",
        selected[:-1] + [dict(alternative, rank=last["rank"])],
    )
    prepare(panel, out / "guard_authors_r01", f"{sid}/{last['rank']}", arm="W")


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:5]), sys.argv[5])
