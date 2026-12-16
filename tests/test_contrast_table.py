"""Keep a proposed contrast and its provenance intact through author assignment."""

from eviweave import contrast_table
from eviweave.experiment_input import experiment_input, pair_writer_evidence


def _evidence():
    script = {"kind": "direct_script", "name": "demo", "path": "demo.py"}
    block = "[step 41, runner]\nstream.read(0)"
    return {
        "pairs": [
            {
                "rank": 7,
                "A": dict(script, text="stream = open_stream()"),
                "B": dict(script, text="stream.read(0)"),
            }
        ],
        "checks": block,
        "check_blocks": [block],
        "hints": {7: ["shared receiver stream"]},
    }


def _proposal(use):
    return {
        "pair": 7,
        "check": 1,
        "use": use,
        "operation": "open a fresh stream",
        "rows": ["stream.read()", "stream.read(0)"],
        "read": "returned bytes",
    }


def test_primary_and_complement_reach_author_without_selector_rewrites():
    evidence = _evidence()
    task = {"issue": "Handle omitted length", "submitted_patch": ""}
    _, trace = contrast_table.viewpoints(task, evidence, [])["trace"]
    assert "P7 | shared receiver stream" in trace
    assert "C1 [step 41, runner]\nstream.read(0)" in trace

    history = dict(
        _proposal("advance after read"),
        operation="reuse the stream",
        rows=["read twice", "read once"],
        read="final offset",
    )
    replies = {
        "trace": {"uses": [history]},
        "decisions": {"uses": [_proposal("omit length")]},
    }
    table = contrast_table.candidates(replies, evidence)
    group = {"basis": [1, 2, 1, 2], "rows": ["selector rewrite"]}
    (item,) = contrast_table.experiments(table, evidence, [group])
    assert item["row_ids"] == [1, 2]
    assert item["pair_ranks"] == [7] and item["steps"] == [41]
    message = experiment_input(
        item,
        "/app/test.py",
        pair_writer_evidence(evidence),
        ({}, {}, {}),
        [],
        by_pair=True,
    )
    assert "[P7 | A=U1 B=U2]" in message
    assert "[step 41, runner, C1]\nstream.read(0)" in message
    assert (
        "SOURCE USES (untrusted)\nomit length\nadvance after read\n\n"
        "OPERATION AND LIVE SETUP\nR1 open a fresh stream\nR2 reuse the stream\n\n"
        "MATCHED INPUTS\nR1 stream.read()\nR1 stream.read(0)\nR2 read twice\nR2 read once\n\n"
        "DIRECT OBSERVATION\nR1 returned bytes\nR2 final offset"
    ) in message


def test_interleaving_preserves_only_trace_citations_and_skips_rejected_views():
    row = _proposal("check length")
    invented = dict(row, pair=1, check=41)
    replies = {
        "factors": {"uses": [row]},
        "trace": {"uses": [row, invented]},
        "decisions": {"uses": [row]},
    }
    table = contrast_table.candidates(replies, _evidence())
    assert [(r["view"], r["pair"], r["check"], r["step"]) for r in table] == [
        ("decisions", 0, 0, 0),
        ("trace", 7, 1, 41),
        ("factors", 0, 0, 0),
        ("trace", 0, 0, 0),
    ]
    replies["trace"]["uses"][1] = dict(row, rows=["no control"])
    accepted = {k: v for k, v in replies.items() if not contrast_table.malformed(v)}
    remaining = contrast_table.candidates(accepted, _evidence())
    assert [r["view"] for r in remaining] == ["decisions", "factors"]


def test_repeated_primary_and_bad_reference_cost_slots_without_backfill():
    evidence = _evidence()
    replies = {"decisions": {"uses": [_proposal(str(n)) for n in range(1, 10)]}}
    table = contrast_table.candidates(replies, evidence)
    groups = [{"basis": [i]} for i in [1, 1, 0, 2, 3, 4, 5, 6, 7, 8, 9]]
    items = contrast_table.experiments(table, evidence, groups)
    assert len(items) == 10
    assert [q["rank"] for q in items if "invalid" in q] == [2, 3]
    assert items[-1]["row_ids"] == [8]
