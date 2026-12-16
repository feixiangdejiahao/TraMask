"""A ranked instruction stays grounded in its own use, independently of other slots."""

from eviweave.contrast_design import execution_focus, ground_contrast
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)


def test_cited_pair_and_specific_consumer_are_retrieved_together():
    def pair(rank, body):
        return {"rank": rank, "A": {"text": "open()"}, "B": {"text": body}}

    pairs = [pair(1, "save()"), pair(2, "send()"), pair(3, "consumeBuffer()")]
    checks = "\n\n".join(
        f"[step {n}, runner]\n{call}()"
        for n, call in enumerate(["open", "save", "flush", "send", "consumeBuffer"], 1)
    )
    item = {
        "pair_ranks": [2],
        "contrast": "compare consumeBuffer with and without prior send",
        "variation": "omit optional metadata",
    }
    uses, nearby = ground_contrast(item, pairs, checks)
    assert [p["rank"] for p in uses] == [2, 3]
    assert "consumeBuffer()" in nearby and nearby.count("[step ") == 4
    focus = execution_focus(item, nearby)
    assert item["contrast"] in focus and item["variation"] in focus


def test_code_property_is_distinct_from_account_metadata():
    calls = "observe user.name on the same instance\nstate.user.name is read"
    assert redact(calls) == calls
    for text in [
        'git config --local "user.name" Someone',
        "user.name = Someone",
        "person@example.invalid",
    ]:
        assert redact(text) == "[identity omitted]"


def test_pair_label_indexes_rows_even_when_some_source_ranks_are_missing():
    from eviweave.contrast_design import located_contrast

    pairs = [
        {"rank": r, "A": {"text": word}, "B": {"text": ""}}
        for r, word in ((1, "consume"), (4, "commit"), (7, "consume"))
    ]
    row = {"contrast": "consume", "pair_ranks": [2]}
    selected, _ = located_contrast(row, pairs, "")
    assert [pair["rank"] for pair in selected] == [4, 1]
    assert row["pair_ranks"] == [2]


def test_plain_use_and_matched_input_do_not_need_an_optional_variation():
    from eviweave.contrast_design import projected_focus

    item = {
        "contrast": "read after changing context",
        "binding": "reuse the first handle",
    }
    content = projected_focus(
        item,
        "/app/tests/check.py",
        [],
        "open()",
        ({"tests/test.py": "from lib import read\nread()"}, {}, {}),
        [],
        paired=True,
    )
    assert "from lib import read" in content
    assert item["contrast"] in content and item["binding"] in content
    assert "OPTIONAL CONTROL" not in content
