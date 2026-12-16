"""Ablations begin at evidence projection. A slot cannot spend a second native attempt."""

import json

import pytest

from eviweave.artifacts import read_json, write_json
from eviweave.experiment_input import (
    PROGRAM,
    align_conditions,
    experiment_input,
    writer_evidence,
)
from eviweave.probe import reported_row_phases
from eviweave.transfer import (
    design_input,
    grounded_uses,
    implementation_input,
    selection,
    usage_input,
)
from eviweave.usage_projection import project_uses
from experiments.behavioral_masking.construct_transfer_20261212.close_plan import close
from experiments.behavioral_masking.construct_transfer_20261212.compare import (
    permutation,
)
from experiments.behavioral_masking.construct_transfer_20261212.plan import (
    inputs,
    paired_inputs,
)


def examples():
    return [
        {
            "rank": i,
            "A": {
                "path": "example.py",
                "kind": "direct_script",
                "name": "body",
                "text": f"invoke_{i}(1)",
            },
            "B": {
                "path": "example.py",
                "kind": "direct_script",
                "name": "body",
                "text": f"alternative_{i}(2)",
            },
            "code_connections": [{"calls": [{"name": "forbidden_original_link"}]}],
        }
        for i in (1, 3, 7, 8)
    ]


TASK = {"issue": "Handle calls", "submitted_patch": ""}
Q = {
    "basis": [1],
    "operation": "change the key",
    "rows": ["try a repeated key", "preserve the other value"],
    "read": "read count",
}
SLOT = "/app/tests/test_example.py"


def test_permutation_fixes_anchors_and_uses_each_b_once():
    pairs = examples()
    shuffled = paired_inputs(pairs, "shuffled")
    assert shuffled == paired_inputs(pairs, "shuffled")
    assert [p["A"] for p in pairs] == [p["A"] for p in shuffled]
    assert sorted(p["b_rank"] for p in shuffled) == [1, 3, 7, 8]
    assert all(p["rank"] != p["b_rank"] for p in shuffled)
    for arm in ("real", "shuffled"):
        assert "forbidden_original_link" not in project_uses(
            paired_inputs(pairs, arm), {}
        )


def test_moving_all_b_ranks_can_still_recover_original_text_pairs():
    pairs = examples()[:2]
    pairs[1]["A"] = pairs[0]["A"]
    actual = {"pairs": paired_inputs(pairs, "real"), "checks": "observed"}
    mixed = {"pairs": paired_inputs(pairs, "shuffled"), "checks": "observed"}
    stats = permutation(actual, mixed, {"pairs": [], "checks": ""})
    assert stats["same_b"] == 0
    assert stats["intact"] == 2 and not stats["fully_shuffled"]
    mixed["checks"] = "a different verification history"
    with pytest.raises(ValueError, match="trajectory evidence"):
        permutation(actual, mixed, {"pairs": [], "checks": ""})


def test_links_are_the_only_difference_given_identical_fragments_and_checks():
    checks = "[step 3, submitted version, runner]\ncheck_count(2)"
    pairs = examples()
    pairs[0]["A"] = pairs[1]["A"]
    arms = [inputs(pairs, checks, arm) for arm in ("real", "shuffled", "unpaired")]
    assert arms[0]["links"] != arms[1]["links"] and not arms[2]["links"]
    assert len(arms[0]["fragments"]) == 7
    prompts = [usage_input(TASK, a) for a in arms]
    assert len({(s, p.partition("SUGGESTED LINKS")[0]) for s, p in prompts}) == 1
    assert all(
        writer_evidence(TASK["issue"], a) == writer_evidence(TASK["issue"], arms[0])
        for a in arms
    )
    edge = arms[0]["links"][-1]
    ids = [edge["A"], edge["B"]]
    suggestions = grounded_uses(
        {"uses": [{"sources": ids, "step": 3, "use": "read count"}]}, arms[0]
    )
    written = []
    for a in arms:
        (slot,) = selection({"selected": [Q]}, a, suggestions)
        if a is arms[0]:
            assert slot["pair_ranks"] == [8]
        prompt = experiment_input(
            slot, SLOT, writer_evidence(TASK["issue"], a), ({}, {}, {}), []
        )
        for uid in ids:
            assert f"--- U{uid} " in prompt
            assert a["fragments"][uid - 1]["text"] in prompt
        assert "check_count" in prompt
        written.append(prompt)
    assert len(set(written)) == 1


def test_history_without_links_and_no_history_have_distinct_semantics():
    checks = "[step 3, earlier version, runner]\ncheck_count(2)"
    history = inputs([], checks, "unpaired")
    blank = inputs(examples(), checks, "none")
    _, h = usage_input(TASK, history)
    _, n = usage_input(TASK, blank)
    assert "check_count" in h and "check_count" not in n
    raw = {
        "uses": [{"use": "compare two counts", "sources": [5], "pair": 1, "step": 3}]
    }
    for a in [blank, history]:
        uses = grounded_uses(raw, a)
        assert not uses[0]["sources"] and "pair" not in uses[0]
        (slot,) = selection({"selected": [Q]}, a, uses)
        focus = experiment_input(
            slot, SLOT, writer_evidence(TASK["issue"], a), ({}, {}, {}), []
        )
        assert ("check_count" in focus) == (a == history)
        if a == blank:
            assert uses[0]["origin"] == "hypothesis" and not uses[0]["step"]
            _, g = implementation_input(TASK, uses, [], merged=True)
            _, d = design_input(TASK, uses, [], ["gate"])
            assert "hypothesis" in g and "check_count" not in g + d


def test_design_only_sees_row_numbers_but_writer_receives_the_original_sources():
    evidence = inputs(examples(), "[step 7, inline, runner]\ncheck()", "real")
    uses = [
        {"sources": [3, 2], "step": 7, "use": "exercise a delegated read"},
        {"sources": [1], "step": 0, "use": "allocate"},
        {"sources": [4], "step": 0, "use": "delete"},
    ]
    for _, prompt in (
        implementation_input(TASK, uses, [], merged=True),
        implementation_input(TASK, uses, [], merged=False),
        design_input(TASK, uses, [], ["keep enabled"]),
    ):
        assert '"sources"' not in prompt
        assert 'R1. {"step": 7, "use": "exercise a delegated read"}' in prompt
    (item,) = selection({"selected": [Q]}, evidence, uses)
    assert item["source_ids"] == [2, 3] and item["steps"] == [7]
    assert item["basis"] == uses[:1]


def test_writer_example_is_a_valid_mixed_observation():
    sample, _ = json.JSONDecoder().raw_decode(PROGRAM[PROGRAM.index('{"rows":') :])
    assert reported_row_phases({"outcome": "returned", "value": sample}) == [
        "observed",
        "operation",
    ]


def test_multiple_step_headers_survive_excerpts_and_failed_runners_are_not_setup():
    blocks = [
        f"[step {i}, earlier version, runner exit 1]\n" + ("first()\n" * 350)
        for i in range(1, 4)
    ]
    e = inputs([], "\n\n".join(blocks), "unpaired")
    q = dict(Q, basis=[1, 2, 3])
    uses = [{"sources": [], "step": i, "use": "read count"} for i in range(1, 4)]
    (slot,) = selection({"selected": [q]}, e, uses)
    prompt = experiment_input(
        slot, SLOT, writer_evidence(TASK["issue"], e), ({}, {}, {}), []
    )
    assert all(f"[step {i}," in prompt for i in range(1, 4))
    assert "RELATED SETUP" not in prompt


EMPTY = inputs([], "", "none")


def test_limit_by_original_order_without_filling_unallocated_slots():
    proposals = [dict(Q, rows=[str(i)]) for i in range(12)]
    result = selection(
        {"selected": proposals}, EMPTY, [{"sources": [], "step": 0, "use": "example"}]
    )
    assert [r["change"] for r in result] == [str(i) for i in range(10)]
    assert (
        len(
            selection(
                {"selected": proposals[:9]},
                EMPTY,
                [{"sources": [], "step": 0, "use": "example"}],
            )
        )
        == 9
    )


def test_incomplete_planner_row_uses_its_place_without_a_substitute():
    chosen = selection(
        {"selected": [dict(Q, read=""), Q]},
        EMPTY,
        [{"sources": [], "step": 0, "use": "example"}],
    )
    assert chosen[0]["invalid"] and chosen[1]["rank"] == 2


def test_condition_preserved_at_one_related_consumer_without_new_slots():
    rows = [
        dict(Q, operation=operation, basis=[])
        for operation in ("cache.load(config)", "cache.delete(config)", "cache.flush()")
    ]
    selected = selection({"selected": rows}, EMPTY, [])
    activate = "cache.load(config) when config is empty"
    assignments = align_conditions(selected, [activate, "cache", "unrelated"])
    assert assignments == {1: [activate], 2: [], 3: []}
    context = experiment_input(
        selected[0],
        SLOT,
        writer_evidence(TASK["issue"], EMPTY),
        ({}, {}, {}),
        [],
        assignments[1],
    )
    assert activate in context and Q["read"] in context


def test_setup_uses_an_untruncated_runner_while_keeping_the_lost_observation():
    history = (
        "[step 5, edit 4 -> 5, submitted version, runner]\n- assert count == 1\n\n"
        "[step 6, inline, runner]\n…\nprint(count, key)\n\n"
        "[step 7, inline, runner]\nclient = create()\nclient.change(key)\nprint(count)"
    )
    e = inputs(examples(), history, "real")
    (row,) = selection(
        {"selected": [Q]}, e, [{"sources": [], "step": 5, "use": "read count"}]
    )
    prompt = experiment_input(
        row, SLOT, writer_evidence(TASK["issue"], e), ({}, {}, {}), []
    )
    assert "assert count == 1" in prompt
    assert "client = create()" in prompt and "[step 6," not in prompt


def test_malformed_reply_never_redistributes_budget_or_hides_a_program_error(tmp_path):
    plan = tmp_path / "plan"
    write_json(plan / "plan.json", {"cases": ["A", "B"], "stages": ["uses", "design"]})
    original = plan / "cases" / "A" / "selection.json"
    write_json(original, [Q])
    bad = plan / "cases" / "B"

    def record(text):
        write_json(
            bad / "uses/response.json",
            {"choices": [{"finish_reason": "stop", "message": {"content": text}}]},
        )

    record('{"uses":[{"use":"count"}]}')
    with pytest.raises(ValueError, match="cannot be attributed"):
        close(plan, tmp_path / "not_closed")
    record('{"uses":[], "uses":[1]}')
    out = tmp_path / "closed"
    close(plan, out)
    assert not (bad / "selection.json").exists()
    assert read_json(out / "cases/A/selection.json") == read_json(original)
    blocked = read_json(out / "cases/B/selection.json")
    assert len(blocked) == 10 and all(
        "duplicate JSON field" in r["invalid"] for r in blocked
    )
