"""Freeze one additional block on the same ordered, numbered cards."""

import sys
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.behavior_paths import Uses
from eviweave.open_paths import CONTRACT, cards, request
from eviweave.role_alignment import syntax_key
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def freeze(base, out, sid):
    frozen = read_json(base / sid / "question.json")
    args, _, events = inputs(sid, read_json(base / sid / "stats.json")["external"])
    idx = Uses(*args[:5], events, syntax_key=syntax_key)
    prompt, anchors = cards(idx, args[4], read_json(base / sid / "choices.json"))
    assert frozen == {"system": CONTRACT, "text": prompt}
    augmented, new = request(idx, args[4], read_json(base / sid / "choices.json"))
    assert anchors == new and augmented.startswith(prompt)
    print(sid, len(augmented) - len(prompt))
    write_json(out / sid / "question.json", {"system": CONTRACT, "text": augmented})


if __name__ == "__main__":
    base, out = map(Path, sys.argv[1:3])
    out.mkdir()
    for k in sys.argv[3:]:
        freeze(base, out, k)
