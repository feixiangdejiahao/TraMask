"""Frozen plans must reach the same writer and evidence layout as live plans."""

import sys

import pytest
from test_grounded import materials

from eviweave import grounded
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import run


@pytest.mark.parametrize(
    ("method", "program", "extra", "order"),
    [
        ("grounded_reuse", grounded.REUSE_PROGRAM, [], "shared"),
        (
            "grounded_reuse",
            grounded.REUSE_PROGRAM,
            ["--original-writer-order"],
            "original",
        ),
        ("grounded_minimal", grounded.MINIMAL_PROGRAM, [], "original"),
    ],
)
def test_saved_plan_writer(tmp_path, monkeypatch, method, program, extra, order):
    sid = "S004"
    ranked, out = tmp_path / "plan", tmp_path / "gen"
    folder = ranked / "cases" / sid
    cp = {"head": "a" * 40, "image_id": "test"}
    slot = {
        "checkpoint": cp,
        "command": "pytest",
        "files": [{"destination": "/app/test_demo.py"}],
        "timeout": 120,
    }
    task = {
        "issue": "Read the result",
        "patch_added_files": set(),
        "submitted_patch": "",
    }
    evidence = dict(materials(), cross=method, changes={})
    write_json(
        ranked / "plan.json",
        {
            "model": "deepseek-flash",
            "method": method,
            "cases": [sid],
            "arm": "real",
            "stages": ["design"],
        },
    )
    write_json(folder / "checkpoint.json", cp)
    write_json(folder / "evidence.json", evidence)

    def contrast(n):
        item = {"keep": "setup", "control": "old", "variant": "new", "read": "result"}
        if method == "grounded_reuse":
            return dict(
                item,
                sources={
                    "keep": ["C1"],
                    "control": [],
                    "variant": [f"P{n}.A"],
                    "read": [],
                },
            )
        return dict(item, pairs=[n], checks=[1])

    items = grounded.experiments({"selected": [contrast(1), {}, contrast(2)]}, evidence)
    write_json(folder / "selection.json", items)

    def inputs(cases, *, repo_reader):
        return (
            {sid: task},
            {sid: []},
            {sid: {"__delivered_slot__": slot}},
            {sid: {"__base_slot__": {"checkpoint": cp}}},
        )

    prompts = {}

    def capture(messages, tools, directory, tag, *, model):
        assert model == "deepseek-flash"
        assert messages[0]["content"] == program
        prompts[directory.parent.name] = messages[1]["content"]
        return {"choices": [{"finish_reason": "stop", "message": {}}]}

    monkeypatch.setattr(run, "CASES", [sid])
    monkeypatch.setattr(run, "load_blind_case_inputs", inputs)
    monkeypatch.setattr(run.BaseRepoReader, "paths_at", lambda self, **kw: [])
    monkeypatch.setattr(run, "send", capture)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run.py",
            str(out),
            "--ranked",
            str(ranked),
            "--transfer",
            "--project",
            "--turns",
            "2",
            *extra,
        ],
    )
    run.main()
    assert read_json(out / "plan.json")["writer_order"] == order
    assert set(prompts) == {"slot_01", "slot_03"}
    assert (
        "read(original)" in prompts["slot_01"]
        and "show(value)" not in prompts["slot_01"]
    )
    assert (
        "show(value)" in prompts["slot_03"]
        and "read(original)" not in prompts["slot_03"]
    )
    for prompt in prompts.values():
        shared_first = prompt.index("HISTORICAL EXAMPLE") < prompt.index("CITED USES")
        assert shared_first == (order == "shared")
