"""A run may include several checks of different operations."""

from eviweave.experiment_input import experiment_input, pair_writer_evidence
from eviweave.transfer import selection


def _render(blocks, rows):
    def part(call):
        return {
            "kind": "direct_script",
            "path": "demo.py",
            "name": "demo",
            "text": call,
        }

    evidence = pair_writer_evidence(
        {
            "pairs": [
                {"rank": 2, "A": part("fetch(client)"), "B": part("fetch(data)")},
                {"rank": 7, "A": part("send(data)"), "B": part("recv(data)")},
            ],
            "checks": "\n\n".join(blocks),
            "check_blocks": blocks,
        }
    )
    choice = {
        "basis": list(range(1, len(rows) + 1)),
        "operation": "fetch(client)",
        "rows": ["fetch(data)"],
        "read": "result",
    }
    (item,) = selection({"selected": [choice]}, evidence, rows, by_pair=True)
    return experiment_input(
        item, "/app/test.py", evidence, ({}, {}, {}), [], by_pair=True
    )


def test_first_cited_pair_and_exact_checks_beat_word_overlap():
    message = _render(
        [
            "[step 9, runner exit 1]\nfetch(client)",
            "[step 9, runner]\nold_call()",
            "[step 9, runner]\nnew_call()",
        ],
        [
            {"pair": 0, "check": 0, "step": 0, "use": "hypothesis"},
            {"pair": 7, "check": 3, "step": 9, "use": "after"},
            {"pair": 2, "check": 2, "step": 9, "use": "before"},
            {"pair": 7, "check": 3, "step": 9, "use": "control"},
        ],
    )
    assert "[P7 | A=U3 B=U4]\n[P2 | A=U1 B=U2]" in message
    assert message.count("[P7 |") == 1
    assert "send(data)" in message and "recv(data)" in message
    assert (
        "[step 9, runner, C3]\nnew_call()\n\n[step 9, runner, C2]\nold_call()"
        in message
    )
    assert message.count("[step 9,") == 2
    assert message.count("new_call()") == 1


def test_uncited_question_can_use_related_pair_without_claiming_a_check():
    message = _render([], [{"pair": 0, "check": 0, "step": 0, "use": "hypothesis"}])
    assert "[P2 | A=U1 B=U2]" in message
    assert "no cited pair" in message
    assert "HISTORICAL EXAMPLE" not in message


def test_middle_of_long_check_keeps_the_only_trigger():
    body = "setup()\n" * 200 + "change_consumer()\n" + "cleanup()\n" * 120
    message = _render(
        ["[step 9, runner]\n" + body],
        [{"pair": 2, "check": 1, "step": 9, "use": "read after change"}],
    )
    assert "[step 9, runner, C1]\n" + body in message
