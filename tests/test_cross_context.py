from eviweave.cross_context import design_input, experiments
from eviweave.experiment_input import pair_context, pair_writer_evidence


def evidence():
    def part(code):
        return {"path": "test.py", "kind": "direct_script", "name": "run", "text": code}

    return {
        "cross": "cross_c",
        "pairs": [
            {"rank": 1, "A": part("read()"), "B": part("read(1)")},
            {"rank": 3, "A": part("read()"), "B": part("consume(item)")},
            {"rank": 5, "A": part("unrelated()"), "B": part("unused()")},
        ],
        "relations": {"3": "source binding"},
        "processes": ["P1.A s14_c0:1 runner"],
        "check_blocks": [
            "[step 14, runner]\nbaseline()",
            "[step 14, runner]\nread_after()",
        ],
    }


def row():
    return {
        "anchor": 1,
        "borrow": [3],
        "checks": [2],
        "keep": "read the object",
        "transfer": "transfer the consumer",
        "control": "read()",
        "variant": "read(1)",
        "read": "observe",
    }


def test_borrow_uses_original_fragment_labels_and_only_cited_check_at_same_step():
    e = evidence()
    _, prompt = design_input("compare public reads", e)
    (item,) = experiments({"selected": [row()]}, e)
    assert item["steps"] == [14]
    _, uses, history, other = pair_context(item, "read", pair_writer_evidence(e))
    assert "P1.A = P3.A" in prompt and "P1.A = P3.A" in uses
    assert "source binding" in uses and "P3.B" in uses and "unrelated()" not in uses
    assert history == "C2 " + e["check_blocks"][1] and not other


def test_missing_anchors_and_checks_never_start_extra_tests():
    items = experiments(
        {
            "selected": [
                row(),
                row(),
                dict(row(), anchor=3, checks=[3]),
                dict(row(), anchor=2),
            ]
        },
        evidence(),
    )
    assert [i["rank"] for i in items if "invalid" in i] == [2, 3, 4]
    assert len(experiments({"selected": [row()] * 12}, evidence())) == 10


def test_no_missing_evidence_filled_from_another_arm():
    e = dict(evidence(), cross="cross_a", relations={}, processes=[], check_blocks=[])
    _, prompt = design_input("compare public reads", e)
    assert "source binding" not in prompt and "baseline()" not in prompt
    (item,) = experiments({"selected": [dict(row(), checks=[])]}, e)
    _, uses, history, other = pair_context(item, "", pair_writer_evidence(e))
    assert "source binding" not in uses and history == other == ""
