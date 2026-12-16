"""The selected relation, both inputs and the read must reach the same writer."""

import pytest

from eviweave.agent_tools import parse_json_reply
from eviweave.experiment_input import experiment_input, pair_writer_evidence
from eviweave.joint_contrast import design_input, experiments, hypotheses
from eviweave.paired_transfer import pair_input, pair_suggestions


def example(code):
    return {"path": "test.py", "kind": "direct_script", "name": "run", "text": code}


def test_order_independent_source_identity_and_matched_table():
    task = {"issue": "do not lose state", "submitted_patch": ""}
    evidence = {
        "pairs": [
            {"rank": 1, "A": example("unrelated()"), "B": example("enable()")},
            {"rank": 3, "A": example("enable()"), "B": example("measure(obj)")},
        ],
        "checks": "[step 7, runner]\nold = create()\nold.open()",
    }
    assert "[P3 | A=U2 B=U3]" in pair_input(task, evidence)
    uses = pair_suggestions(
        {
            "uses": [
                {"pair": 1, "step": 7, "use": "irrelevant"},
                {"pair": 3, "step": 7, "use": "changed setting and object together"},
                {"pair": 2, "step": 88, "use": "hypothetical"},
                {"pair": 0, "step": 7, "use": "after close"},
            ]
        },
        evidence,
    )
    assert [(r["pair"], r["step"]) for r in uses] == [(1, 7), (3, 7), (0, 0), (0, 7)]
    assert uses[2]["origin"] == "hypothesis"
    uses.extend(hypotheses("Independent caller", ["read old state"]))
    uses.extend(hypotheses("Implementation choice", ["set x after creation"]))
    table = design_input(task, uses)
    assert "read old state" in table and "4. after close" in table
    assert "2. changed setting and object together" in table
    assert "3. hypothetical" in table
    contrast = {
        "basis": [2, 4, 5, 6],
        "operation": "call old.open()",
        "a0": "create before enable",
        "a1": "create after enable",
        "b0": "omit flag",
        "b1": "flag=True",
        "read": "read old.status before close",
    }
    reply = {"selected": [dict(contrast, basis=[99])] + [contrast] * 10}
    records = experiments(reply, evidence, uses)
    assert len(records) == 10 and records[0]["invalid"]
    q = records[1]
    assert q["rank"] == 2 and q["pair_ranks"] == [3] and q["steps"] == [7]
    assert q["change"].splitlines() == [
        "00: create before enable | omit flag",
        "01: create before enable | flag=True",
        "10: create after enable | omit flag",
        "11: create after enable | flag=True",
    ]
    for invalid in (dict(contrast, b1="omit flag"), dict(contrast, a0=None)):
        assert experiments({"selected": [invalid]}, evidence, uses)[0]["invalid"]
    shown = experiment_input(
        q,
        "/app/test.py",
        pair_writer_evidence(evidence),
        ({}, {}, {}),
        [],
        by_pair=True,
    )
    for part in [
        uses[1]["use"],
        uses[4]["use"],
        contrast["operation"],
        uses[5]["use"],
        q["change"],
        contrast["read"],
    ]:
        assert part in shown
    assert "[P3 | A=U2 B=U3]" in shown and "unrelated()" not in shown
    assert "[step 7, runner]" in shown


def test_duplicate_evidence_is_never_silently_replaced():
    with pytest.raises(ValueError, match="duplicate JSON field"):
        parse_json_reply('{"P1":"old","P1":"replacement"}')
