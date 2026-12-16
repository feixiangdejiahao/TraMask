"""Inspect the real program profiles and their directed evidence receipts."""

from copy import deepcopy

import pytest

from experiments.behavioral_masking.observation_ranking_20261214.frozen import describe, select
from eviweave.program_search import program_profile


def domain(*texts):
    programs = [
        {"id": str(i), "path": "example.py", "text": text}
        for i, text in enumerate(texts)
    ]
    analyses = [program_profile(p) for p in programs]
    pairs = [
        {
            "a": 0,
            "b": b,
            "common": sorted(
                analyses[0]["operations"].keys() & analyses[b]["operations"].keys()
            ),
            "bytes": len(texts[0].encode()) + len(code.encode()),
        }
        for b, code in enumerate(texts[1:], 1)
    ]
    return programs, analyses, pairs


def base():
    return [
        {
            "rank": b,
            "A": "0",
            "B": str(b),
            "pair_index": b - 1,
            "source_frames": [],
            "source_relations": [],
        }
        for b in (1, 2)
    ]


def test_inverse_order_preserves_first_and_marks_original_utf8_sites():
    data = domain(
        "setup('ä')\nx = make()\nx.start()\nassert x.ready",
        "a = make()\na.start()",
        "b = make()\nb.start()",
        "c = make()\nsetup('ß')\nc.start()",
    )
    old = base()
    frozen = deepcopy(old)
    head, change = select(*data, old, budget=2)
    assert old == frozen
    assert head == old[0]
    assert (change["A"], change["B"], change["rank"]) == ("0", "3", 2)
    assert change["pair_index"] == 2 and set(change["operation_sites"]) == {"0", "3"}
    text = describe(2, {"A": data[0][0], "B": data[0][3]}, change["observation"])
    assert "read P2.A L4 assert x.ready" in text
    assert "setup P2.B L2 setup('ß')" in text


@pytest.mark.parametrize(
    "donor",
    [
        "c = make()\nc.start()\nsetup(1)\nc.start()",
        "c = make()\nsetup(1)\nd.start()",
        "c = make()\ndef nested():\n    setup(1)\nc.start()",
    ],
)
def test_order_needs_the_original_receiver_in_one_scope(donor):
    data = domain(
        "setup(0)\nx = make()\nx.start()\nassert x.ready",
        "a = make()\na.start()",
        "b = make()\nb.start()",
        donor,
    )
    assert select(*data, base(), budget=2) == base()


def test_preserve_source_links_and_unique_api():
    data = domain(
        "setup(0)\nx = make()\nx.start()\nassert x.ready\nfinish()",
        "a = make()\na.start()",
        "b = make()\nb.start()\nfinish()",
        "c = make()\nsetup(1)\nc.start()",
    )
    assert select(*data, base(), budget=2) == base()
    linked = base()
    linked[1]["source_frames"] = [{"returned_proposal_ref": 0}]
    data = domain(
        "setup(0)\nx = make()\nx.start()\nassert x.ready",
        "a = make()\na.start()",
        "b = make()\nb.start()",
        "c = make()\nsetup(1)\nc.start()",
    )
    assert select(*data, linked, budget=2) == linked


def test_joint_call_needs_two_independent_reads_after_the_same_event():
    source = """s = store()
s.read(kind(group))
s.read(kind(group(key)))
fire(key)
a = s.read(kind(group))
assert a == 0
b = s.read(kind(group(key)))
assert b == 2
"""
    peers = (
        "s = store()\ns.read(k)",
        "s = store()\ns.read(m)",
        "s = store()\ns.read(kind(other), flag)",
    )
    data = domain(source, *peers)
    row = select(*data, base(), budget=2)[1]
    hint = row["observation"]
    assert hint["kind"] == "joint"
    assert source.encode()[slice(*hint["A"]["between"])] == b"fire(key)"
    for wrong in [
        source.replace("fire(key)\n", ""),
        source.replace("assert b == 2", ""),
        source.replace("kind(group)", "kind(group(other))"),
        source + "s.read(kind(group),kind(group(key)))\n",
    ]:
        assert select(*domain(wrong, *peers), base(), budget=2) == base()


def test_empty_context_budget_uses_matching_observed_slots_only():
    data = domain(
        "y = parse('a', 1)\nassert y.valid",
        "v = parse('b', 1)\nassert v.valid",
        "z = parse('c', 2)\nassert z.valid",
        "parse('d', 1)",
    )
    (row,) = select(*data, [], budget=3)
    assert row["B"] == "1"
    assert row["observation"]["kind"] == "contrast"
    assert select(*data, [], budget=0) == []
    assert select(*data, base(), budget=2) == base()
    data[2][0]["returned_consumer_only"] = True
    assert select(*data, [], budget=3) == []
