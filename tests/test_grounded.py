from eviweave import grounded
from eviweave.experiment_input import pair_context, pair_writer_evidence


def materials():
    def part(code):
        return {
            "kind": "direct_script",
            "name": "main",
            "path": "demo.py",
            "text": code,
        }

    return {
        "cross": "grounded",
        "neighbors": "src/demo.py",
        "operations": [],
        "pairs": [
            {"rank": 1, "A": part("read(original)"), "B": part("read(altered)")},
            {"rank": 2, "A": part("run(value); show(value)"), "B": part("run()")},
        ],
        "relations": {"1": "alternate settings", "2": "call to consumer"},
        "changes": {"1": "Keep original and change only the first option."},
        "check_blocks": grounded.edits(
            [
                "[step 10, file read only]\nshow(hidden)",
                "[step 13, edit 12 -> 13, runner exit 1]\n@@ ...\n-old()\n+new()",
                "[step 14, edit 13 -> 14, file read only]\n@@ ...\n-drop()\n+other()",
            ]
        ),
    }


def test_grounded_changes_survive_and_allocation_counts_invalid_slots():
    e = materials()
    row = {
        "pairs": [2],
        "checks": [1],
        "keep": "same subject",
        "rows": ["implicit", "partial", "explicit"],
        "read": "live",
    }
    items = grounded.experiments(
        {
            "selected": [row, dict(row, checks=[2]), dict(row, pairs=[4])]
            + [dict(row, read=f"field{i}") for i in range(10)]
        },
        e,
    )
    assert [i["rank"] for i in items] == list(range(1, 11))
    assert items[0]["pair_ranks"] == [1]
    assert e["changes"]["1"] in items[0]["change"]
    assert [i["rank"] for i in items if "invalid" in i] == [3, 4]
    _, uses, history, _ = pair_context(items[1], "", pair_writer_evidence(e))
    assert (
        "run(value)" in uses
        and "call to consumer" in uses
        and "read(original)" not in uses
    )
    assert "-old()" in history and "+new()" in history and "drop()" not in history
    assert items[1]["change"].splitlines() == ["implicit", "partial", "explicit"]


def test_design_uses_only_production_changes_and_keeps_citations_optional():
    e = materials()
    task = {
        "issue": "test the getter",
        "submitted_patch": "diff --git a/lib.py b/lib.py\n+def read(): pass\ndiff --git a/tests/test_lib.py b/tests/test_lib.py\n+hidden()",
    }
    _, message = grounded.design_input(task, e)
    assert "def read()" in message and "hidden()" not in message
    assert e["changes"]["1"] in message
    assert "run(value)" in message and "read(original)" in message
    row = {
        "pairs": [],
        "checks": [],
        "keep": "foo()",
        "rows": ["A", "B"],
        "read": "log",
    }
    item = grounded.experiments({"selected": [row]}, e)[1]
    _, uses, history, _ = grounded.writer_context(item, e)
    assert not uses and not history


def test_reserved_edit_is_independent_of_open_planning():
    e = materials()
    fixed = grounded.fixed_experiments(e)
    assert fixed == grounded.experiments({"selected": []}, e)
    assert len(fixed) == 1
    assert fixed[0]["change"].endswith(e["changes"]["1"])


def test_minimal_comparison_preserves_both_explicit_inputs_and_rejects_missing_cells():
    e = materials()
    e["cross"] = "grounded_minimal"
    row = {
        "pairs": [2],
        "checks": [],
        "keep": "one call",
        "control": "zero",
        "variant": "one",
        "read": "both",
    }
    fixed, item, bad = grounded.experiments(
        {"selected": [row, dict(row, variant="")]}, e
    )
    assert fixed["rank"] == 1 and item["change"] == "Control zero\nVariant one"
    assert bad["rank"] == 3 and "invalid" in bad
    _, uses, _, _ = pair_context(item, "", pair_writer_evidence(e))
    assert "run(value)" in uses


def test_challenge_cannot_displace_a_fixed_edit_or_the_original_usage():
    e = materials()
    e["cross"] = "grounded_challenge"
    task = {
        "issue": "check read",
        "submitted_patch": "diff --git a/mod.py b/mod.py\n+def new_read(): pass",
    }
    _, prompt = grounded.design_input(task, e)
    assert "new_read" not in prompt
    row = {
        "pairs": [2],
        "checks": [],
        "keep": "call",
        "rows": ["A", "B"],
        "read": "both",
    }
    original = grounded.experiments({"selected": [row, dict(row, pairs=[0]), row]}, e)
    _, request = grounded.challenge_input(task, original, e)
    assert "new_read" in request and "Slot 2" in request and "Slot 4" in request
    assert "Slot 3" not in request and "Slot 1" not in request
    assert "Slot 2 (P2)" in request and "Slot 4 (P2)" in request
    assert request.count("call to consumer") == 1
    assert "alternate settings" not in request
    assert grounded.challenge_input(task, [original[0], original[2]], e) is None
    variants = [{"slot": 4, "input": "D"}, {"slot": 2, "input": "C"}]
    enhanced, reason = grounded.add_inputs(original, e, {"selected": variants})
    assert not reason and enhanced[0] == original[0] and enhanced[2] == original[2]
    assert enhanced[1]["change"] == "A\nB\nEXTRA INPUT: C"
    assert enhanced[3]["change"] == "A\nB\nEXTRA INPUT: D"
    for bad in (variants[:1], variants * 2, [dict(variants[0], slot=1)]):
        planned, reason = grounded.add_inputs(original, e, {"selected": bad})
        assert reason and planned == original


def test_ten_fixed_programs_need_no_planning_request(tmp_path, monkeypatch):
    import time

    from eviweave.artifacts import read_json
    from experiments.behavioral_masking.construct_cross_20261213 import inputs
    from experiments.behavioral_masking.construct_default_20261213.schedule import Trial
    from experiments.behavioral_masking.construct_transfer_20261212.score import (
        planning_usage,
    )

    trial = Trial(
        time.monotonic(),
        tmp_path / "plan",
        tmp_path / "history",
        method="grounded_challenge",
    )
    e = dict(
        materials(),
        cross=trial.method,
        changes={str(i): f"edit {i}" for i in range(1, 11)},
    )
    monkeypatch.setattr(inputs, "inputs", lambda sid, pairs, method, checks: e)
    for sid in trial.meta["cases"]:
        trial.plan(None, sid, None, None, {"head": sid}, None, {})
    assert not list(trial.out.rglob("request.json"))
    selected = read_json(
        trial.out / "cases" / trial.meta["cases"][0] / "selection.json"
    )
    assert [item["rank"] for item in selected] == list(range(1, 11))
    assert all(item["change"].startswith("FIXED CHANGE:") for item in selected)
    usage = planning_usage({"ranked": str(trial.out), "transfer": "real"})
    assert usage["requests"] == usage["total_tokens"] == 0
