from experiments.behavioral_masking.relation_sufficiency_20261213.replay import (
    named_rows,
)
from experiments.behavioral_masking.relation_sufficiency_20261213.report import (
    first_supported,
)


def test_execution_pairs_rows_by_condition_and_retains_early_failure():
    control = {"input": "original", "phase": "observed", "value": False}
    variant = {"input": "transferred", "phase": "setup", "error": "ParseError"}
    event = {"outcome": "returned", "value": {"rows": [variant, control]}}
    status, rows = named_rows(event)
    assert status == "ok" and rows == {"original": control, "transferred": variant}
    event["value"]["rows"] = [control, control]
    assert named_rows(event) == ("wrong_input_labels", {})


def test_original_hit_does_not_credit_a_transfer_or_every_family_of_the_pair():
    probe = {
        "case": "case",
        "rank": 2,
        "identity": "pair",
        "arm": "ab",
        "origin": "default_contrast",
        "mode": "primary",
        "key": "key",
        "why": "original failed",
        "intent": "G1 G2",
        "moved": "-",
        "original": "G2",
        "any_hit": "G2",
    }
    rows = first_supported([probe], {("case", "pair"): ["G1", "G2"]})
    assert [(r["family"], r["moved"], r["any_hit"]) for r in rows] == [
        ("G1", 0, 0),
        ("G2", 0, 1),
    ]
