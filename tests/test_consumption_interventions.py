"""End-to-end checks over real client syntax and small local consumers."""

import json

import pytest

from eviweave.behavior_paths import Uses
from eviweave.consumption import consumption_paths, route_window
from eviweave.exit_windows import exit_windows
from eviweave.joint_inputs import joint_inputs
from eviweave.observation_frontier import path_facts
from eviweave.open_paths import Anchor
from tests.path_fixtures import call_sites


def clients(*texts, suffix="py"):
    programs = [
        {
            "id": f"client{i}",
            "label": f"X{i}" if i else "U1",
            "path": "example." + suffix,
            "text": text,
            "kind": "direct_script",
        }
        for i, text in enumerate(texts)
    ]
    ws = {"uses": programs, "indices": [0], "neighbors": list(range(1, len(texts)))}
    return Uses(ws, programs, call_sites(programs), (), "process make finish", {})


def anchors(index):
    return {
        f"{a}.{j + 1}": Anchor((a, j), tuple(c["range"]))
        for (a, j), c in index.calls.items()
    }


HOST = """obj = make()
alias = obj
obj.start(5)
obj = make()
obj.reset()
p = process(alias, strict=True)
row = finish(p)
print(row.data, row.errors)
print(alias.count)
"""
PEER = """obj = make()
v = process(obj, strict=False)
print(v.data)
"""


def test_multiple_reads_keep_the_owner_and_reject_an_incomplete_visible_schedule():
    index = clients(HOST, PEER)
    paths = {
        index.text("U1", p.read): p for p in consumption_paths(index, labels=["U1"])
    }
    for field in ("row.data", "row.errors"):
        assert [index.call(at) for at in route_window(index, paths[field])] == [
            "make()",
            "obj.start(5)",
            "process(alias, strict=True)",
            "finish(p)",
        ]
    assert [index.call(at) for at in route_window(index, paths["alias.count"])] == [
        "make()",
        "obj.start(5)",
        "process(alias, strict=True)",
    ]
    visible = anchors(index)
    routes = {}
    lines = path_facts(index, visible, routes=routes)
    line = next(s for s in lines if "row.errors" in s)
    assert "after U1.2" in line and "X1.2" in line
    assert routes[line.split()[0]] == paths["row.errors"]
    del visible["U1.2"]
    reduced = {}
    assert all(
        "row.errors" not in s for s in path_facts(index, visible, routes=reduced)
    )
    assert paths["row.errors"] not in reduced.values()


def test_joint_condition_remains_live_to_the_matching_projection():
    index = clients(HOST, PEER)
    edits = list(joint_inputs(index))
    assert {e.delta.observer for e in edits} == {"row.data", "row.errors"}
    for edit in edits:
        assert [index.call(p) for p in edit.window] == [
            "make()",
            "obj.start(5)",
            "process(alias, strict=True)",
            "finish(p)",
        ]
        assert edit.delta.after == "False"
        assert index.text("U1", edit.delta.span) == "True"
    # A match without the original history or without consumption by finish
    # is insufficient. Coverage at one projection does not cover the other.
    seen = HOST.replace("strict=True", "strict=False").replace(", row.errors", "")
    (remaining,) = joint_inputs(clients(HOST, PEER, seen))
    assert remaining.delta.observer == "row.errors"
    assert not list(joint_inputs(clients(HOST, PEER, HOST.replace("True", "False"))))


def test_two_conditions_on_one_call_keep_the_other_input_and_not_the_result_check():
    a = "r=process(strict=True, items=[])\nprint(r.data)"
    b = "r=process(strict=False, items=[2])\nprint(r.data)"
    changes = {e.delta.before: e.delta.after for e in joint_inputs(clients(a, b))}
    assert changes == {"True": "False", "[]": "[2]"}
    assert not list(
        joint_inputs(
            clients(
                "check(build(extra())).same(true);",
                "check(build()).same(false);",
                suffix="ts",
            )
        )
    )


def test_repeated_joint_donors_do_not_multiply_identical_interventions():
    host = "r=process(strict=True, items=[])\nprint(r.data)"
    donor = "r=process(strict=False, items=[2])\nprint(r.data)"
    # The first copy lives in the host, so both transfers need a second label.
    index = clients(donor + "\n" + host, *([donor] * 40))
    changes = list(joint_inputs(index))
    assert len(changes) == 2
    assert {e.donor[0] for e in changes} == {"X1"}
    assert {e.delta.after for e in changes} == {"False", "[2]"}

    # A guard and a different literal remain distinct evidence.
    guarded = "if ready:\n    " + donor.replace("\n", "\n    ")
    index = clients(host, donor, donor, guarded, donor.replace("[2]", "[3]"))
    variants = {(e.donor[0], e.delta.after) for e in joint_inputs(index)}
    assert ("X3", "[2]") in variants and ("X4", "[3]") in variants
    assert not any(label == "X2" for label, _ in variants)
    index.observed["X2"] = {"runs": [{"scope": "script", "exit": 0}]}
    assert any(e.donor[0] == "X2" for e in joint_inputs(index))


@pytest.mark.parametrize(
    "change",
    [
        HOST.replace("obj.start(5)", "if maybe:\n    obj.start(5)"),
        HOST.replace("row = finish(p)", "p.reset()\nrow = finish(p)"),
        HOST.replace("row = finish(p)", "p.value = 0\nrow = finish(p)"),
    ],
)
def test_a_conditional_or_overwritten_version_cannot_supply_a_joint_history(change):
    assert not list(joint_inputs(clients(change, PEER)))


NORMAL = """def sample():
    task = open_task(1, chunks=parts(), mode="incremental")
    assert not task.finished
    out = list(task.pull())
    assert task.finished

def parts():
    yield b"welcome"
    yield b"end"
"""
GUARDED = """task = open_task(1, mode="instant", context=ctx, chunks=b"bad")
try:
    list(task.pull())
except ValueError:
    pass
"""


def test_second_item_changes_without_eager_delivery_or_early_cleanup():
    index = clients(NORMAL, GUARDED)
    (edit,) = exit_windows(index)
    assert edit.at[0] == "U1"
    assert edit.delta.observer == "task.finished"
    assert 'b"welcome"' in edit.keep and 'b"bad"' in edit.variant
    assert "list(task.pull())" in edit.read and "before any cleanup" in edit.read
    req = json.loads(json.dumps(dict(edit.requirements)))
    assert req["min_consumed"] == 2 and req["min_returned"] == 1 and req["cleanup"]
    assert req["prefix_items"] == [{"__ew_bytes": list(b"welcome")}]
    assert req["control_item"] == {"__ew_bytes": list(b"end")}
    assert req["variant_item"] == {"__ew_bytes": list(b"bad")}

    class Task:
        def __init__(self, _, chunks, mode):
            assert mode == "incremental"
            self.finished = False
            self.chunks = chunks
            self.pulled = []
            tasks.append(self)

        def pull(self):
            for item in self.chunks:
                self.pulled.append(item)
                if item == b"bad":
                    raise ValueError(item)
                yield item
            self.finished = True

    tasks = []
    scope = {"open_task": Task}
    lo, hi = edit.delta.span
    assert NORMAL[lo:hi] == 'b"end"'
    exec(NORMAL, scope)  # noqa: S102 - fixed local executable example
    scope["sample"]()
    exec(NORMAL[:lo] + edit.delta.after + NORMAL[hi:], scope)  # noqa: S102
    with pytest.raises(ValueError):
        scope["sample"]()
    assert [(t.pulled, t.finished) for t in tasks] == [
        ([b"welcome", b"end"], True),
        ([b"welcome", b"bad"], False),
    ]


@pytest.mark.parametrize(
    "change",
    [
        NORMAL.replace("sample()", "sample(parts)"),
        NORMAL.replace("assert not task.finished", "next(task.pull())"),
        NORMAL.replace('yield b"welcome"', 'if flag:\n        yield b"welcome"'),
        NORMAL.replace(
            "assert task.finished", "task.close()\n    assert task.finished"
        ),
    ],
)
def test_unproved_or_already_consumed_sequences_are_not_promoted(change):
    assert not any(edit.requirements for edit in exit_windows(clients(change, GUARDED)))


@pytest.mark.parametrize(
    "use",
    [
        "items.append(1)",
        "items[:]=[1]",
        "if cond: items=[1]",
        "alias=items; alias.append(1)",
    ],
)
def test_not_a_closed_value_after_a_possible_write(use):
    donor = "r=process(strict=False,items=[2])\nprint(r.data)"
    host = "items=[]\n%s\nr=process(strict=True,items=items)\nprint(r.data)"
    assert not list(joint_inputs(clients(host % use, donor)))
    assert list(joint_inputs(clients(host % "", donor)))
    later = (host % "").replace("print(r.data)", "clear(r)\nprint(r.data)")
    assert all(
        r.delta.observer != "r.data" for r in joint_inputs(clients(later, donor))
    )


def test_single_item_and_saved_adapter_still_require_consumption():
    from tests.test_path_reach import GUARDED, NORMAL

    host = NORMAL.replace("    yield '2'\n", "").replace(
        "out = list(owner.parse())", "it = enumerate(owner.parse())\nout = list(it)"
    )
    peer = GUARDED.replace("list(owner.parse())", "list(enumerate(owner.parse()))")
    (row,) = exit_windows(clients(host, peer))
    assert "it = enumerate(owner.parse())\nlist(it)" in row.read
    required = dict(row.requirements)
    assert required["min_consumed"] == 1 and required["control_item"] == "3"
    assert required["min_returned"] == 0 and required["exhaust"]


@pytest.mark.parametrize(
    "items,expected", [(("abc~", "def~"), "bad~"), (("~abc", "~def"), "~bad")]
)
def test_independently_observed_boundary_is_kept_without_a_format_list(items, expected):
    from tests.test_path_reach import GUARDED, NORMAL

    host = NORMAL.replace("'2'", repr(items[0])).replace("'3'", repr(items[1]))
    other = NORMAL.replace("yield '2'", "yield '~'")
    (row,) = exit_windows(clients(host, GUARDED, other))
    assert dict(row.requirements)["variant_item"] == expected
    assert row.support[0][0] == "X2"
    for separate in (
        "",
        other.replace("parse", "decode"),
        other.replace("parse()", "parse(raw=True)"),
        other.replace("list(owner.parse())", "owner.parse()"),
        other.replace("Channel(", "Channel(opts=4,"),
    ):
        (plain,) = exit_windows(clients(host, GUARDED, separate))
        assert dict(plain.requirements)["variant_item"] == "bad" and not plain.support


def test_argument_evaluation_can_mutate_an_earlier_operand():
    host = (
        "x=[]\ny=x\nr=process(items=y, strict=True, marker=x.append(0))\nprint(r.data)"
    )
    donor = "r=process(items=[2], strict=False)\nprint(r.data)"
    assert not list(joint_inputs(clients(host, donor)))


def test_chained_assignment_does_not_prove_a_value_unchanged():
    host = "x=y=[]\nx.append(0)\nr=process(items=y,strict=True)\nprint(r.data)"
    donor = "r=process(items=[2],strict=False)\nprint(r.data)"
    assert not list(joint_inputs(clients(host, donor)))
