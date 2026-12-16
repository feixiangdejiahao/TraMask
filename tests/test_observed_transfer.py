from eviweave import observed_transfer
from eviweave.experiment_input import _bound_sources
from eviweave.linked_trace import history_blocks
from eviweave.program_search import program_profile


def test_api_and_utf8_interval_both_identify_the_call_and_its_consumer():
    program = {
        "path": "demo.py",
        "text": '# 测试\na = run("first")\nprint(a.status)\nb = run("second")\nprint(b.status)\n',
    }
    calls = program_profile(program)["occurrences"]
    second = [c for c in calls if c["api"] == "run"][1]
    site = second["range"]
    assert (
        observed_transfer._calls(program, calls, {("print", site)}, set(), "status")
        == ""
    )
    link = observed_transfer._calls(program, calls, {("run", site)}, {"run"}, "status")
    assert link.startswith('run("second") -> ') and "b.status" in link
    assert "a.status" not in link


def test_distinct_history_blocks_at_same_step_are_bound_to_their_own_reads():
    blocks = history_blocks("[step 5, runner]\nprint(a)\n\n[step 5, runner]\nprint(b)")
    data = {
        "pairs": [{"rank": 1}, {"rank": 2}],
        "check_blocks": blocks,
        "changes": {},
        "routes": {1: "source -> read a", 2: "source -> read b"},
    }
    trace = {
        "uses": [
            {"pair": 2, "check": 2, "use": "retain b"},
            {"pair": 1, "check": 1, "use": "change a"},
        ]
    }
    rows = observed_transfer.candidates({"trace": trace}, data)
    proposal = {
        "operation": "run",
        "basis": [1, 2],
        "rows": ["old", "new"],
        "read": "both",
    }
    (q,) = observed_transfer.experiments({"selected": [proposal]}, data, rows)
    pairs, history, _ = _bound_sources(q, "inspect b", data)
    assert [p["rank"] for p in pairs] == [2, 1]
    assert q["steps"] == [5]
    assert history == "[step 5, runner, C2]\nprint(b)\n\n[step 5, runner, C1]\nprint(a)"
    assert "P1 source -> read a" in q["read"] and "P2 source -> read b" in q["read"]


def test_rejected_view_cannot_erase_a_fixed_input_or_spend_an_extra_slot():
    data = {"changes": {5: "preserve the empty value"}, "routes": {5: "submit -> done"}}
    rows = observed_transfer.candidates({"decisions": {"gates": ["new input"]}}, data)
    plan = {"operation": "submit", "basis": [2], "rows": ["usual case"], "read": "done"}
    slots = observed_transfer.experiments({"selected": [plan] * 10}, data, rows)
    assert len(slots) == 10
    assert slots[-1]["pair_ranks"] == [5]
    assert slots[-1]["change"] == "preserve the empty value"
    assert slots[0]["change"] == "usual case"


def test_short_selection_can_bind_more_than_one_fixed_change():
    data = {"changes": {1: "first", 2: "second"}, "routes": {}}
    rows = observed_transfer.candidates({}, data)
    proposal = {"operation": "run", "basis": [1, 2], "rows": ["usual"], "read": "state"}
    slots = observed_transfer.experiments({"selected": [proposal]}, data, rows)
    assert [s["rank"] for s in slots] == [1, 2]
    assert "first" in slots[0]["change"] and "second" in slots[1]["change"]
