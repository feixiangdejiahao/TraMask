"""Verify the causal question reaches execution with its actual sources."""

import pytest

from eviweave.artifacts import write_json
from eviweave.experiment_input import experiment_input, pair_writer_evidence
from eviweave.witness import candidates, choose_input, experiments, viewpoints
from experiments.behavioral_masking.construct_default_20261213.timing import (
    MODEL,
    concurrency,
    requests,
)


def test_decision_and_call_are_retained_without_inventing_a_history():
    def part(call):
        return {
            "text": call,
            "path": "test.py",
            "name": "demo",
            "kind": "direct_script",
        }

    task = {"issue": "Enable the new option for old instances.", "submitted_patch": ""}
    evidence = {
        "pairs": [{"rank": 5, "A": part("c = make()"), "B": part("c.status()")}],
        "checks": "[step 7, runner]\nenable(True)\ncheck(make())",
    }
    views = viewpoints(task, evidence, ["test.py"])
    assert "check(make())" in views["trace"][1]
    assert "check(make())" not in views["decisions"][1]
    assert "check(make())" not in views["factors"][1]
    rows = candidates(
        {
            "trace": {
                "uses": [{"pair": 5, "step": 7, "use": "hold c across enable()"}]
            },
            "factors": {"selected": [{"contrast": "try omission"}]},
            "decisions": {
                "gates": ["cached option at creation, read before and after"]
            },
        },
        evidence,
    )
    prompt = choose_input(task, rows)[1]
    assert all(row["use"] in prompt for row in rows)

    choice = {
        "basis": [3, 1, 2],
        "operation": "c.status()",
        "rows": ["create and enable", "enable then create", "omit argument"],
        "read": "same handle after enable",
    }
    planned, hypothesis = experiments(
        {"selected": [choice, dict(choice, basis=[2, 3])]}, evidence, rows
    )
    assert planned["pair_ranks"] == [5] and planned["steps"] == [7]
    assert hypothesis["steps"] == hypothesis["pair_ranks"] == []
    shown = experiment_input(
        planned,
        "/app/test.py",
        pair_writer_evidence(evidence),
        ({}, {}, {}),
        [],
        by_pair=True,
    )
    assert all(row["use"] in shown for row in rows)
    assert "[P5 | A=U1 B=U2]" in shown
    assert "\n".join(choice["rows"]) in shown and choice["read"] in shown


def test_combined_request_limit_and_handoff():
    windows = {"plan": [[0, 2]] * 12, "gen": [[1, 3]] * 12 + [[2, 3]], "docker": []}
    counts = {k: len(v) for k, v in windows.items()}
    assert concurrency(windows, counts, 3)["llm"] == 24
    windows["gen"][-1] = [1.99, 3]
    with pytest.raises(ValueError, match="llm"):
        concurrency(windows, counts, 3)


@pytest.mark.parametrize(
    "setting", [{"thinking": {"type": "enabled"}}, {"reasoning_effort": None}]
)
def test_default_effort_must_be_absent_even_for_editor(tmp_path, setting):
    file = tmp_path / "cases/S004/agent/turn_02_request.json"
    write_json(file, {"model": MODEL})
    assert requests(tmp_path) == {"S004": 1}
    write_json(file, {"model": MODEL, **setting})
    with pytest.raises(ValueError, match="both effort fields absent"):
        requests(tmp_path)
