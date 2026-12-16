"""R13 retains the planned pair, identifiers, caller and observation."""

from eviweave.experiment_input import experiment_input, pair_writer_evidence
from eviweave.paired_transfer import decision_input, pair_input, pair_suggestions
from eviweave.transfer import selection


def fragment(code):
    return {"path": "test.py", "text": code, "kind": "direct_script", "name": "run"}


def test_r13_pair_is_not_renumbered_or_replaced_by_two_relevant_fragments():
    left = fragment("old_handle()")
    shared = fragment("activate(handle)")
    right = fragment("after_change(handle)")
    evidence = {
        "pairs": [
            {"rank": 2, "A": left, "B": shared},
            {"rank": 7, "A": shared, "B": right},
        ],
        "checks": "[step 2, runner exit 1]\nold_handle()\n\n[step 8, runner]\nuse_new()",
    }
    task = {"issue": "Keep the old handle", "submitted_patch": ""}
    assert "[P7 | A=U2 B=U3]" in pair_input(task, evidence)
    rows = pair_suggestions(
        {"uses": [{"pair": 7, "step": 2, "use": "Compare U1 after activation."}]},
        evidence,
    )
    prompt = decision_input(task, [], rows, gates=["activate first"])
    assert "R1." in prompt and '"pair":' not in prompt
    proposal = {
        "basis": [1],
        "operation": "old_handle()",
        "rows": ["old_handle()"],
        "read": "count",
    }
    (q,) = selection({"selected": [proposal]}, evidence, rows, by_pair=True)
    assert q["pair_ranks"] == [7]

    def render(source):
        return experiment_input(
            q,
            "/app/test.py",
            pair_writer_evidence(source),
            ({}, {}, {}),
            [],
            by_pair=True,
        )

    msg = render(evidence)
    assert "[P7 | A=U2 B=U3]" in msg
    assert "--- U2 direct_script test.py run\nactivate(handle)" in msg
    assert "--- U3 direct_script test.py run\nafter_change(handle)" in msg
    assert "Not shown here: U1" in msg
    assert "RELATED SETUP FROM A RUNNER (ignore assertions)\n[step 8, runner]" in msg
    fixed = render(
        dict(evidence, fixed_pairs=[2], checks="[step 8, runner]\nuse_new()")
    )
    assert "[P2 | A=U1 B=U2]" in fixed
    assert "Step 2 unavailable" in fixed and "after_change(handle)" not in fixed


def test_r13_absent_pair_and_step_are_not_sources():
    usage = {"uses": [{"pair": 7, "step": 42, "use": "read count"}]}
    (row,) = pair_suggestions(
        usage, {"checks": "[step 7, runner]\nread()", "pairs": []}
    )
    assert row == {"pair": 0, "step": 0, "use": "read count", "origin": "hypothesis"}
