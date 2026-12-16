"""Offline checks for the complete Construct token denominator."""

import pytest

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import reviews
from experiments.behavioral_masking.construct_lean_20261212 import score

MODEL = "ds/deepseek-flash"


@pytest.fixture
def v2(tmp_path):
    root = tmp_path / "costs"
    write_json(
        root / "summary.json",
        {
            "model": MODEL,
            "used": {
                "replies": 740,
                "prompt_tokens": 4_823_006,
                "completion_tokens": 5_191_131,
                "total_tokens": 10_014_137,
            },
            "no_response": 33,
        },
    )
    return {"stage": "v2", "root": str(root)}


def _receipt(folder):
    write_json(folder / "request.json", {"model": MODEL})
    write_json(
        folder / "response.json",
        {
            "model": MODEL,
            "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        },
    )


def test_lean_score_charges_reused_design_and_every_new_response(
    tmp_path, monkeypatch, v2
):
    monkeypatch.setattr(score.native.projection, "CASES", ["example"])
    run, replay, out = tmp_path / "run", tmp_path / "replay", tmp_path / "score"
    ranked = tmp_path / "ranked"
    design = [v2, {"stage": "lean", "root": str(ranked)}]
    write_json(
        run / "plan.json",
        {"model": MODEL, "cases": ["example"], "ranked": str(ranked), "design": design},
    )
    write_json(run / "summary.json", {"errors": {}})
    stage = ranked / "cases/example"
    _receipt(stage)
    _receipt(stage / "unused/proposal")
    selection = [{"rank": i} for i in range(1, 11)]
    write_json(stage / "selection.json", selection)
    case = run / "cases/example"
    write_json(case / "frozen.json", {"case": "example", "probes": []})
    root = case / "agentic_construct"
    write_json(root / "selection.json", selection)
    for i in range(1, 11):
        slot = root / "exec" / f"slot_{i:02d}"
        write_json(
            slot / "agent/turn_01_response.json", read_json(stage / "response.json")
        )
        write_json(slot / "discovered_context.json", {"turns": 1, "probe_attempts": []})
    write_json(replay / "plan.json", {"run": str(run), "cases": ["example"]})
    write_json(replay / "graded_rows.json", [])
    review = tmp_path / "review.tsv"
    [portfolio] = reviews.choices(run, replay)
    reviews.write(
        review, [dict(portfolio, judgment="miss", mechanism="x", evidence="no probe")]
    )
    result = score.score(run, replay, out, [review])
    assert read_json(out / "budget.json") == result
    assert read_json(out / "summary.json")["usage"] == result["generation_usage"]
    assert result["static_usage"]["total_tokens"] == 10_014_157
    assert result["usage"] == {
        "requests": 752,
        "responses": 752,
        "prompt_tokens": 4_823_090,
        "completion_tokens": 5_191_167,
        "total_tokens": 10_014_257,
    }
    assert result["usage_complete"] and result["within_budget"]
    assert not result["meets_goal"]
    with pytest.raises(FileExistsError):
        score.score(run, replay, out, [review])


@pytest.mark.parametrize(
    "generation, hits, attempts, missing, goal",
    [
        (8_571_896, 30, 10, 0, True),
        (8_571_897, 30, 10, 0, False),
        (8_571_896, 29, 10, 0, False),
        (8_571_896, 30, 11, 0, False),
        (8_571_896, 30, 10, 1, False),
    ],
)
def test_goal_includes_token_boundary_and_receipts(
    v2, generation, hits, attempts, missing, goal
):
    summary = {
        "model": MODEL,
        "hit_count": hits,
        "direct_count": hits,
        "text_only_count": 0,
        "submissions": 37,
        "reference_comparisons": {"contrast": hits},
        "max_attempts_per_case": attempts,
        "usage": {
            "requests": 370 + missing,
            "responses": 370,
            "prompt_tokens": generation - 1000,
            "completion_tokens": 1000,
            "total_tokens": generation,
        },
    }
    result = score.budget(summary, [dict(v2, usage=score.design_usage(v2))])
    assert result["meets_goal"] is goal
    assert result["limit_exclusive"] == 18_586_034
    assert result["requests_without_usage"] == missing
    if missing:
        assert not result["usage_complete"]
        assert result["saved_fraction"] is None
    else:
        assert result["saved_tokens"] == 37_172_068 - 10_014_137 - generation


def test_static_request_without_receipt_and_orphan_reply(tmp_path, monkeypatch):
    monkeypatch.setattr(score.native.projection, "CASES", ["example"])
    archive = {"root": str(tmp_path), "stage": "lean"}
    folder = tmp_path / "cases/example"
    _receipt(folder)
    write_json(folder / "timeout/request.json", {"model": MODEL})
    usage = score.design_usage(archive)
    assert (usage["requests"], usage["responses"]) == (2, 1)
    (folder / "request.json").unlink()
    with pytest.raises(ValueError, match="missing design request"):
        score.design_usage(archive)


@pytest.mark.parametrize("file", ["request.json", "response.json"])
def test_other_design_model_is_rejected(tmp_path, monkeypatch, file):
    monkeypatch.setattr(score.native.projection, "CASES", ["example"])
    folder = tmp_path / "cases/example"
    _receipt(folder)
    write_json(folder / file, {"model": "other"})
    with pytest.raises(ValueError, match="model"):
        score.design_usage({"root": str(tmp_path), "stage": "lean"})


def test_rejects_incomplete_v2_costs(tmp_path, v2):
    path = tmp_path / "costs/summary.json"
    data = read_json(path)
    data["used"]["total_tokens"] -= 1
    write_json(path, data)
    with pytest.raises(ValueError, match="V2 design baseline"):
        score.design_usage(v2)


def test_reused_ranking_cannot_be_charged_as_only_an_increment(tmp_path):
    write_json(
        tmp_path / "plan.json",
        {
            "ranked": str(score.V2_RANKING),
            "design": [{"stage": "increment", "root": "new-stage"}],
        },
    )
    with pytest.raises(ValueError, match="full V2 design charge"):
        score.score(tmp_path, tmp_path / "evaluation", tmp_path / "out", [])


def test_rejects_underreported_tokens(tmp_path, monkeypatch):
    monkeypatch.setattr(score.native.projection, "CASES", ["example"])
    folder = tmp_path / "cases/example"
    _receipt(folder)
    path = folder / "response.json"
    reply = read_json(path)
    reply["usage"]["total_tokens"] -= 1
    write_json(path, reply)
    with pytest.raises(ValueError, match="inconsistent token"):
        score.design_usage({"root": str(tmp_path), "stage": "lean"})


def test_connection_failure_spends_slot_without_reaching_model(v2):
    summary = {
        "model": MODEL,
        "hit_count": 30,
        "direct_count": 30,
        "text_only_count": 0,
        "submissions": 37,
        "reference_comparisons": {},
        "max_attempts_per_case": 10,
        "usage": {
            "requests": 370,
            "responses": 369,
            "prompt_tokens": 4_000_000,
            "completion_tokens": 3_000_000,
            "total_tokens": 7_000_000,
        },
    }
    design = [dict(v2, usage=score.design_usage(v2))]
    assert not score.budget(summary, design)["meets_goal"]
    budget = score.budget(summary, design, connection_failures=1)
    assert budget["meets_goal"] and budget["usage"]["requests"] == 1110
    assert budget["usage"]["total_tokens"] == 17_014_137


def test_paired_design_keeps_the_binding_but_omits_per_slot_variations(v2):
    summary = score.ROOT / v2["root"] / "summary.json"
    raw = read_json(summary)
    raw["used_by_stage"] = {
        "ranking": {
            "replies": 333,
            "prompt_tokens": 3_260_060,
            "completion_tokens": 3_666_559,
            "total_tokens": 6_926_619,
        },
        "activation": {
            "replies": 370,
            "prompt_tokens": 1_171_694,
            "completion_tokens": 1_190_768,
            "total_tokens": 2_362_462,
        },
        "binding": {
            "replies": 37,
            "prompt_tokens": 391_252,
            "completion_tokens": 333_804,
            "total_tokens": 725_056,
        },
    }
    write_json(summary, raw)
    paired = dict(v2, stage="paired")
    result = score.design_usage(paired)
    assert result["responses"] == 370
    assert result["total_tokens"] == 7_651_675
    del raw["used_by_stage"]["binding"]
    write_json(summary, raw)
    with pytest.raises(ValueError, match="incomplete paired"):
        score.design_usage(paired)
