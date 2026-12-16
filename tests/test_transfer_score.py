"""Check the complete transfer-arm denominator before and after replay."""

import csv

import pytest

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import reviews
from experiments.behavioral_masking.construct_projection_20261212 import evaluate
from experiments.behavioral_masking.construct_transfer_20261212 import score
from tests import test_construct_budget_score
from tests.test_construct_projection_evaluate import _python
from tests.test_lean_score import MODEL, _receipt

case = test_construct_budget_score.case


@pytest.fixture
def arm(case, tmp_path, monkeypatch):
    monkeypatch.setattr(score.native.projection, "CASES", [case.name])
    run = tmp_path / "run"
    design = tmp_path / "ranked"
    write_json(design / "plan.json", {"arm": "shuffled", "stages": ["design", "edit"]})
    choices = design / "cases" / case.name
    _receipt(choices / "design")
    _receipt(choices / "edit")
    root = case / "agentic_construct"
    write_json(choices / "selection.json", read_json(root / "selection.json"))
    write_json(
        run / "plan.json",
        {
            "model": MODEL,
            "cases": [case.name],
            "ranked": str(design),
            "transfer": "shuffled",
        },
    )
    for slot in (root / "exec").iterdir():
        write_json(slot / "agent/turn_01_request.json", {"model": MODEL})
    # The earlier slot fixture recorded one answer and a failed second request.
    write_json(root / "exec/slot_01/agent/turn_02_request.json", {"model": MODEL})
    write_json(
        run / "summary.json", {"errors": {"example/1": "ConnectTimeout timeout"}}
    )
    return run


def test_cost_before_and_after_native_replay(arm, tmp_path, monkeypatch):
    check = score.score(arm, None, tmp_path / "cost", None)
    assert "meets_goal" not in check
    assert check["arm"] == "shuffled"
    assert check["static_usage"]["total_tokens"] == 20
    assert check["generation_usage"]["total_tokens"] == 100
    assert check["usage"]["total_tokens"] == 120
    assert check["usage"]["requests"] == 13
    assert check["usage"]["responses"] == 12
    assert check["slot_counts"]["no_probe"] == 6
    assert check["native_attempts"] == 3
    assert check["connection_failures_before_send"] == 1
    assert check["within_budget"]

    monkeypatch.setattr(evaluate, "run_in_slot", _python)
    slots = {
        k: {"checkpoint": {"head": k[0].upper()}} for k in ("delivered", "reference")
    }
    replay = tmp_path / "evaluation"
    write_json(replay / "plan.json", {"run": str(arm), "cases": ["example"]})
    root = arm / "cases/example"
    events = [
        evaluate.replay_one(root, replay / "cases/example", slots, i, probe)
        for i, probe in enumerate(read_json(root / "frozen.json")["probes"], 1)
    ]
    write_json(replay / "graded_rows.json", events)
    review = tmp_path / "reviews.tsv"
    row = test_construct_budget_score.direct(list(reviews.choices(arm, replay))[1])
    reviews.write(review, [row])
    out = tmp_path / "score"
    full = score.score(arm, replay, out, [review])
    assert read_json(out / "budget.json") == full
    assert all(full[k] == v for k, v in check.items())
    assert full["hit_count"] == full["reference_comparisons"]["contrast"] == 1
    assert not full["meets_goal"]
    with (out / "evidence.tsv").open() as f:
        [row] = csv.DictReader(f, delimiter="\t")
    assert (row["rank"], row["slot_rank"], row["reproduced"]) == ("1", "5", "True")


def test_unknown_paid_requests_block_gate(arm, tmp_path):
    write_json(arm / "summary.json", {"errors": {"example/1": "ReadTimeout timeout"}})
    (tmp_path / "ranked/cases/example/edit/response.json").unlink()
    check = score.score(arm, None, tmp_path / "cost", None)
    assert check["requests_without_usage"] == 2
    assert not check["usage_complete"]
    assert not check["within_budget"]


def test_declared_design_stage_must_be_charged(arm, tmp_path):
    (tmp_path / "ranked/cases/example/edit/request.json").unlink()
    with pytest.raises(ValueError, match="missing planned request"):
        score.score(arm, None, tmp_path / "cost", None)


def test_frozen_stage_charged_in_full_even_if_reused(arm, tmp_path):
    stage = tmp_path / "ranked/cases/example/design"
    original = tmp_path / "first_version"
    stage.rename(original)
    stage.symlink_to(original, target_is_directory=True)
    result = score.score(arm, None, tmp_path / "cost", None)
    assert result["static_usage"]["requests"] == 2
    assert result["static_usage"]["total_tokens"] == 20
    assert result["usage"]["total_tokens"] == 120


def test_arm_must_match_the_design(arm, tmp_path):
    plan = read_json(arm / "plan.json")
    write_json(arm / "plan.json", dict(plan, transfer="real"))
    with pytest.raises(ValueError, match="generation arm"):
        score.score(arm, None, tmp_path / "cost", None)


def test_missing_generation_request(arm, tmp_path):
    (
        arm / "cases/example/agentic_construct/exec/slot_09/agent/turn_01_request.json"
    ).unlink()
    with pytest.raises(ValueError, match="missing generation request"):
        score.score(arm, None, tmp_path / "cost", None)


@pytest.mark.parametrize(
    "total, hits, attempts, missing, passes",
    [
        (8_000_000, 30, 10, 0, True),
        (8_000_001, 30, 10, 0, False),
        (8_000_000, 29, 10, 0, False),
        (8_000_000, 30, 11, 0, False),
        (8_000_000, 30, 10, 1, False),
    ],
)
def test_gate_is_inclusive(total, hits, attempts, missing, passes):
    summary = {
        "model": MODEL,
        "submissions": 37,
        "hit_count": hits,
        "direct_count": hits,
        "text_only_count": 0,
        "reference_comparisons": {"contrast": hits},
        "native_attempts": 370,
        "slot_counts": {"admitted": 370},
        "max_attempts_per_case": attempts,
        "usage": {
            "requests": 370 + missing,
            "responses": 370,
            "prompt_tokens": total - 2500,
            "completion_tokens": 500,
            "total_tokens": total - 2000,
        },
    }
    static = {
        "requests": 37,
        "responses": 37,
        "prompt_tokens": 1000,
        "completion_tokens": 1000,
        "total_tokens": 2000,
    }
    result = score.budget(summary, static)
    assert result["usage"]["total_tokens"] == total
    assert result["meets_goal"] is passes
    if passes:
        summary.update(
            direct_count=29,
            text_only_count=1,
            reference_comparisons={"contrast": 29, "blocked": 1},
        )
        result = score.budget(summary, static)
        assert result["meets_original_goal"]
        assert not result["meets_goal"]


def test_all_planning_requests_rejected_preserve_unknown_usage(arm, tmp_path):
    for stage in ("design", "edit"):
        (tmp_path / "ranked/cases/example" / stage / "response.json").unlink()
    result = score.score(arm, None, tmp_path / "cost", None)
    assert result["static_usage"]["total_tokens"] == 0
    assert result["requests_without_usage"] == 2
    assert not result["usage_complete"] and not result["within_budget"]
    assert result["usage"]["total_tokens"] == result["generation_usage"]["total_tokens"]
