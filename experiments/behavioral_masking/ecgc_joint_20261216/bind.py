"""Apply one delivered-only binding per request, recording any role-label renaming."""

import argparse
import json
import re
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.callback_types import CallbackCheck
from eviweave.path_selection import select
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs


def local_roles(text):
    return re.sub(r"(?m)^([AB]) \[U[0-9]+\]", r"\1", text)


def apply(base, wave, out, key, role_replay, cards_only):
    args, manifest, observed = inputs(
        key, read_json(base / key / "stats.json")["external"]
    )
    old = read_json(wave / key / "request.json")["messages"]
    reply = read_json(wave / key / "parsed.json")
    record = {}

    def answer(system, text):
        assert not record
        if cards_only:
            text, sep, _ = text.rpartition(
                "\n\nONLY these fragments are runnable targets: "
            )
            assert sep and not role_replay
        assert read_json(base / key / "question.json") == {
            "system": system,
            "text": text,
        }
        assert old[0]["content"] == system
        if role_replay:
            from eviweave.reentry_contrast import _ROLES

            assert system == _ROLES
            assert local_roles(old[1]["content"]) == local_roles(text)
        else:
            assert old[1]["content"] == text
        record.update(
            request=str(wave / key / "request.json"),
            role_replay=role_replay,
            cards_only=cards_only,
            exact=old[1]["content"] == text,
        )
        return reply

    study = {}
    new = select(
        *args,
        observed=observed,
        issues=[],
        ask=answer,
        study=study,
        callback_check=CallbackCheck(manifest),
    )
    frozen = read_json(base / key / "choices.json")
    provisional = study["provisional"]
    count = sum(row.get("path", {}).get("origin") == "program" for row in new)
    displaced = len(frozen) - count
    assert record and 0 <= displaced <= len(provisional) and len(new) <= 10
    removed = set(provisional[-displaced:]) if displaced else set()
    kept = (r for r in frozen if r["rank"] not in removed)
    expected = [dict(r, rank=i) for i, r in enumerate(kept, 1)]
    assert json.loads(json.dumps(new[:count])) == expected
    record.update(
        locked=len(frozen) - len(provisional),
        displaced=displaced,
        total=len(new),
        invalid=sum("invalid" in c for c in new),
    )
    write_json(out / key / "choices.json", new)
    write_json(out / key / "uses.json", args[0]["uses"])
    print(key, record)
    return record


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base", type=Path)
    p.add_argument("wave", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("keys", nargs="+")
    p.add_argument("--role-replay", action="store_true")
    p.add_argument("--cards-only", action="store_true")
    a = p.parse_args()
    a.out.mkdir()
    write_json(
        a.out / "summary.json",
        {
            k: apply(a.base, a.wave, a.out, k, a.role_replay, a.cards_only)
            for k in a.keys
        },
    )
