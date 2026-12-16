"""The same path, evidence and budget rules apply across unrelated small programs."""

import pytest

from experiments.behavioral_masking.ecgc_20261215.selection import select
from experiments.behavioral_masking.ecgc_20261215.transcript import bind
from tests.path_fixtures import call_sites, proposals

USE = "const plan = build(1); const r = render(plan); print(r.name);"


def test_follow_the_next_consumer_but_do_not_replay_a_known_composition():
    (row,) = proposals(USE, "build(2);", "build(3);", issue="render build")
    assert "build(2)" in row["variant"]
    assert "after render" in row["read"] and "r.name" in row["read"]
    assert row["path"]["window"][0]["direct"]["arg0"] == row["path"]["at"]["call"]
    assert row["path"]["edit"]["before"] == "1"
    assert proposals(USE, "render(build(2));", issue="render build")
    assert not proposals(
        USE, "const v=render(build(2));print(v.name);", issue="render build"
    )
    assert not proposals(
        USE.replace("render(plan)", "render(other)"), "build(2);", issue="render build"
    )
    assert not proposals(
        USE.replace("print", "r.change();print"), "build(2);", issue="render build"
    )


@pytest.mark.parametrize("scope,code", [("script", 0), ("script", 1), ("suite", 0)])
def test_one_program_path_does_not_settle_the_entire_contract(scope, code):
    programs = [
        {"id": str(j), "path": "/app/a.ts", "text": t}
        for j, t in enumerate((USE, "build(2);"))
    ]
    ws = {
        "indices": [0],
        "neighbors": [1],
        "uses": [
            dict(p, label=l, kind="direct_script")
            for p, l in zip(programs, ("U1", "X1"), strict=True)
        ],
    }
    observed = {
        0: {"runs": [{"scope": "script", "exit": 0}]},
        1: {"runs": [{"scope": scope, "exit": code}]},
    }
    calls = []

    def propose():
        calls.append(True)
        return []

    (row,) = select(
        ws,
        programs,
        call_sites(programs),
        [],
        "build plan",
        (),
        propose,
        issues=[],
        observed=observed,
    )
    assert len(calls) == 1
    assert row["path"]["executions"] == {"U1": observed[0], "X1": observed[1]}


@pytest.mark.parametrize(
    "before,after,host",
    [
        ("a fast mark end", "a mark end", "a fast mark raw"),
        ("z abc fast", "z abc", "abc fast"),
        ("a abc hot end", "a abc cold end", "a abc hot end extra"),
        ("a abc end", "a abc red end", "a abc end extra"),
    ],
)
def test_literal_edits_use_a_local_anchor_at_any_position(before, after, host):
    (row,) = proposals(
        f'const r = inspect("outer({host})");print(r.value);',
        f'inspect("inner({before})"); inspect("inner({after})");',
    )
    assert f"outer({before})" in row["control"]
    assert f"outer({after})" in row["variant"]


def test_identical_control_and_change_is_charged_as_invalid():
    ws = {"indices": [0], "neighbors": [1], "uses": [{"label": "U1"}, {"label": "X1"}]}
    (r,) = bind(
        ws,
        {
            "selected": [
                {
                    "host": "U1",
                    "donor": "X1",
                    "keep": "data",
                    "control": "apply",
                    "variant": "apply ",
                    "read": "count",
                }
            ]
        },
    )
    assert r == {"rank": 1, "invalid": "identical control and change"}


def test_returned_consumer_frame_does_not_license_an_input_graft():
    from eviweave.behavior_paths import Uses

    programs = [
        {"id": str(j), "path": "/app/a.ts", "text": t}
        for j, t in enumerate((USE, "build(2);"))
    ]
    ws = {
        "indices": [0, 1],
        "neighbors": [],
        "uses": [{"label": "U1"}, {"label": "U2"}],
    }
    pair = {
        "A": "0",
        "B": "1",
        "source_relations": [],
        "source_frames": [
            {"returned_proposal_ref": 0, "host": {"api": "render"}},
            {
                "kind": "input_context_graft",
                "proposal": {"host_operation": {"api": "build"}},
            },
        ],
    }
    index = Uses(ws, programs, call_sites(programs), [pair], "build", {})
    assert index.relations["U1", "U2"] == [("input_context_graft", "build", "input")]
