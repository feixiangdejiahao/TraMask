"""Independent slot accounting and attribution against local native replays."""

import csv

import pytest

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_budget_20261212 import reviews, score
from experiments.behavioral_masking.construct_projection_20261212 import evaluate
from tests.test_construct_projection_evaluate import _probe, _python


@pytest.fixture
def case(tmp_path):
    case_dir = tmp_path / "run/cases/example"
    root = case_dir / "agentic_construct"
    probes = []
    write_json(root / "selection.json", [{"rank": i} for i in range(1, 11)])
    for i in range(1, 11):
        slot = root / "exec" / f"slot_{i:02d}"
        write_json(
            slot / "agent/turn_01_response.json",
            {
                "model": "ds/deepseek-flash",
                "usage": {
                    "prompt_tokens": 7,
                    "completion_tokens": 3,
                    "total_tokens": 10,
                },
            },
        )
        if i == 1:
            write_json(slot / "error.json", {"error": "second request timed out"})
            continue
        attempts = []
        if i in (2, 5, 10):
            probe = _probe(
                case_dir,
                f"{slot.name}/exec/01_same",
                "return {'x': sys.argv[1] == 'R'}",
            )
            attempts.append(
                {
                    "candidate_id": "same",
                    "exec_dir": "01_same",
                    "align_status": "setup_error" if i == 2 else "ok",
                }
            )
            if i != 2:
                probe.update(slot_rank=i, construct_rank=len(probes) + 1)
                probes.append(probe)
        write_json(
            slot / "discovered_context.json", {"turns": 1, "probe_attempts": attempts}
        )
    write_json(case_dir / "frozen.json", {"case": case_dir.name, "probes": probes})
    return case_dir


@pytest.fixture
def replayed(case, tmp_path, monkeypatch):
    run, replay = tmp_path / "run", tmp_path / "replay"
    monkeypatch.setattr(score.projection, "CASES", [case.name])
    selection = read_json(case / "agentic_construct/selection.json")
    ranked = tmp_path / "ranked"
    write_json(ranked / "cases" / case.name / "selection.json", selection)
    write_json(
        run / "plan.json",
        {"model": "ds/deepseek-flash", "cases": [case.name], "ranked": str(ranked)},
    )
    monkeypatch.setattr(evaluate, "load_evaluation_context", lambda: ({}, {}))
    monkeypatch.setattr(
        evaluate,
        "slot_for",
        lambda sid, side, history: {"checkpoint": {"head": side[0].upper()}},
    )
    monkeypatch.setattr(evaluate, "run_in_slot", _python)
    evaluate.evaluate(run, replay, [case.name], 2)
    return run, replay


def direct(row):
    return dict(
        row,
        judgment="direct",
        mechanism="condition",
        evidence="x is false",
        comparison="contrast",
        reference_note="x is true",
    )


def test_score_counts_failed_programs_and_links_construct_rank_to_slot(
    replayed, tmp_path
):
    run, replay = replayed
    out = tmp_path / "out"
    choices = list(reviews.choices(run, replay))
    choices[1] = direct(choices[1])
    review = tmp_path / "review.tsv"
    reviews.write(review, choices)
    score.score(run, replay, out, [review])
    result = read_json(out / "summary.json")
    assert result["hits"] == ["example"]
    assert result["max_attempts_per_case"] == result["native_attempts"] == 3
    assert result["probes"] == result["valid_both"] == result["raw_differences"] == 2
    assert result["slot_counts"] == {
        "request_error": 1,
        "no_probe": 6,
        "rejected": 1,
        "admitted": 2,
    }
    assert result["usage"]["total_tokens"] == 100
    assert result["usage"]["responses"] == 10
    assert result["usage"]["requests"] == 11
    with (out / "evidence.tsv").open() as f:
        [row] = csv.DictReader(f, delimiter="\t")
    assert (row["rank"], row["slot_rank"], row["candidate_id"]) == ("1", "5", "same#01")
    assert (
        row["evidence_id"]
        == read_json(replay / "cases/example/01/observation.json")["evidence_id"]
    )
    with (out / "slots.tsv").open() as f:
        slots = list(csv.DictReader(f, delimiter="\t"))
    assert slots[1]["align_status"] == "setup_error"
    assert slots[9]["construct_rank"] == "2"
    with pytest.raises(FileExistsError):
        score.score(run, replay, out, [review])
    assert result["direct_count"] == result["hit_count"] == 1


def test_review_binds_the_exact_script_even_for_identical_rank_and_name(
    replayed, tmp_path
):
    run, replay = replayed
    row = direct(list(reviews.choices(run, replay))[1])
    review = tmp_path / "review.tsv"
    reviews.write(review, [row])
    # Re-evaluate a second script for the same named slot with the same D/R difference.
    case = run / "cases/example"
    frozen = read_json(case / "frozen.json")
    first = frozen["probes"][0]
    first["graft_arm_code"] += "\n# another experiment\n"
    (case / "agentic_construct/exec" / first["exec_dir"] / "probe_run.txt").write_text(
        first["graft_arm_code"]
    )
    write_json(case / "frozen.json", frozen)
    other = tmp_path / "other"
    evaluate.evaluate(run, other, ["example"], 2)
    other_row = list(reviews.choices(run, other))[1]
    assert row["candidate_id"] == other_row["candidate_id"]
    assert row["evidence_id"] != other_row["evidence_id"]
    with pytest.raises(ValueError, match="evidence_id"):
        score.score(run, other, tmp_path / "bad", [review])


@pytest.mark.parametrize("judgment", ["miss", "unknown"])
def test_non_hits_are_bound_to_the_entire_run(replayed, tmp_path, judgment):
    run, replay = replayed
    portfolio, *rest = reviews.choices(run, replay)
    label = dict(
        portfolio,
        judgment=judgment,
        mechanism="not reached",
        evidence="no matched inputs",
    )
    review = tmp_path / "review.tsv"
    reviews.write(review, [label, *rest])
    result = score.score(run, replay, tmp_path / "score", [review])
    assert result["hit_count"] == result["direct_count"] == 0
    assert result["unknown"] == (["example"] if judgment == "unknown" else [])
    wrong = tmp_path / "wrong.tsv"
    reviews.write(wrong, [dict(label, evidence_id=rest[0]["evidence_id"])])
    with pytest.raises(ValueError, match="portfolio evidence_id"):
        score.score(run, replay, tmp_path / "bad", [wrong])


def test_text_only_requires_its_own_reference_judgment(replayed, tmp_path):
    run, replay = replayed
    row = direct(list(reviews.choices(run, replay))[1])
    row.update(judgment="text_only", evidence="raw class name only")
    review = tmp_path / "wrong.tsv"
    reviews.write(review, [row])
    with pytest.raises(ValueError, match="contrast requires a direct"):
        score.score(run, replay, tmp_path / "bad", [review])
    corrected = tmp_path / "correct.tsv"
    reviews.write(
        corrected,
        [dict(row, comparison="blocked", reference_note="initialization stopped")],
    )
    result = score.score(run, replay, tmp_path / "score", [corrected])
    assert result["direct_count"] == 0
    assert result["text_only_count"] == result["hit_count"] == 1
    assert result["reference_comparisons"] == {"blocked": 1}


def test_reject_unbound_legacy_rows_and_duplicate_partitions(replayed, tmp_path):
    run, replay = replayed
    review = tmp_path / "legacy.tsv"
    review.write_text(
        "case\trank\tstatus\tmechanism\tevidence\nexample\t1\thit\tx\ttest\n"
    )
    with pytest.raises(ValueError, match="frozen review template"):
        score.score(run, replay, tmp_path / "bad", [review])
    partition = tmp_path / "part.tsv"
    reviews.write(partition, [direct(list(reviews.choices(run, replay))[1])])
    with pytest.raises(ValueError, match="duplicate judgment"):
        score.score(run, replay, tmp_path / "bad", [partition, partition])


def test_reject_invalid_rank_and_slot(replayed, tmp_path):
    run, replay = replayed
    row = direct(list(reviews.choices(run, replay))[1])
    for field, reason in (
        ("rank", "unknown frozen rank"),
        ("slot_rank", "does not match replay"),
    ):
        review = tmp_path / f"{field}.tsv"
        reviews.write(review, [dict(row, **{field: 9})])
        with pytest.raises(ValueError, match=reason):
            score.score(run, replay, tmp_path / "bad", [review])


def test_rejects_extra_slot_even_without_frozen_candidate(case):
    (case / "agentic_construct/exec/slot_11").mkdir()
    with pytest.raises(ValueError, match="execution slots"):
        score.audit_slots(case)


@pytest.mark.parametrize("slot", ["slot_01", "slot_02", "slot_03"])
def test_rejects_unrecorded_execution_even_after_failure(case, slot):
    _probe(case, f"{slot}/exec/02_unrecorded", "return 1")
    with pytest.raises(ValueError, match="multiple native attempts|scripts disagree"):
        score.audit_slots(case)


def test_rejects_missing_failed_attempt(case):
    (case / "agentic_construct/exec/slot_02/exec/01_same/probe_run.txt").unlink()
    with pytest.raises(ValueError, match="scripts disagree"):
        score.audit_slots(case)


def test_preserves_binding_when_two_slots_use_same_candidate_name(case):
    frozen = read_json(case / "frozen.json")
    frozen["probes"][0]["exec_dir"] = frozen["probes"][1]["exec_dir"]
    write_json(case / "frozen.json", frozen)
    with pytest.raises(ValueError, match="different attempt"):
        score.audit_slots(case)


def test_rejects_other_model_even_in_interrupted_slot(case):
    path = case / "agentic_construct/exec/slot_01/agent/turn_01_response.json"
    write_json(path, {"model": "other"})
    with pytest.raises(ValueError, match="unexpected model"):
        score.audit_slots(case)
