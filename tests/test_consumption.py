"""Recover the same call coordinates and input slots from real source fragments."""

import pytest

from eviweave.behavior_paths import Uses
from eviweave.consumption import consumption_paths
from tests.path_fixtures import call_sites


def analyze(text, path="example.ts"):
    program = {"label": "U1", "path": path, "text": text}
    workspace = {"uses": [program], "indices": [0], "neighbors": []}
    index = Uses(workspace, [program], call_sites([program]), [], "", {})
    return index, list(consumption_paths(index))


def test_nested_return_uses_evaluation_order_and_keeps_one_terminal():
    index, (path,) = analyze(
        'def run():\n    h = open("中文")\n    return measure(h.fetch())\n',
        "check.py",
    )
    assert [index.call(at) for at in path.calls] == [
        'open("中文")',
        "h.fetch()",
        "measure(h.fetch())",
    ]
    assert path.slots == ("receiver", "arg0")
    assert path.kinds == ("direct", "direct")
    assert index.text("U1", path.read) == "return measure(h.fetch())"


@pytest.mark.parametrize("operand,kind", [("copy", "direct"), ("copy.part", "derived")])
def test_alias_survives_a_rebinding_but_a_member_is_not_a_copy(operand, kind):
    index, paths = analyze(f"""
        let x = create(); const copy = x; x = create();
        const y = transform(1, {operand}); print(y.items[0].id);
    """)
    (path,) = (p for p in paths if index.text("U1", p.read) == "y.items[0].id")
    assert path.calls == (index.by_api["create"][0], index.by_api["transform"][0])
    assert path.slots == ("arg1",)
    assert path.kinds == (kind,)


def test_later_lexical_scope_is_not_part_of_the_local_chain():
    index, (path,) = analyze(
        "const x = make(); function f() { const y = use(x); print(y.value); }"
    )
    assert path.calls == (index.by_api["use"][0],)


def test_state_action_on_a_child_carries_only_its_parent_subject_slot():
    index, paths = analyze("""
        const db = open(); const other = open(); const child = db.child();
        lookup(1, db, other); child.write();
        const r = lookup(1, db, other); print(r.name);
    """)
    (path,) = (p for p in paths if "state" in p.kinds)
    assert path.calls == (
        index.by_api["open"][0],
        index.by_api["child"][0],
        index.by_api["write"][0],
        index.by_api["lookup"][1],
    )
    assert path.slots == ("receiver", "receiver", "arg1")
    assert path.kinds == ("direct", "direct", "state")
    assert index.text("U1", path.read) == "r.name"


def test_direct_receiver_and_possible_state_change_reach_the_same_read():
    index, paths = analyze(
        "package app\nfunc run(){ db:=Connect(); db.Read(); db.Write(1); Print(db.Read()) }",
        "client.go",
    )
    first, second = index.by_api["Read"]
    final = [p for p in paths if p.calls[-1] == index.by_api["Print"][0]]
    assert all(p.calls[-2] == second and first not in p.calls for p in final)
    assert {p.kinds for p in final} == {
        ("direct", "direct"),
        ("direct", "state", "direct"),
    }


def test_result_check_does_not_expose_a_historical_predicate_as_the_read():
    index, (path,) = analyze("const f = make(); const y = f(1); expect(y).toBe(42);")
    assert path.slots == ("callable",)
    assert index.text("U1", path.read) == "f(1)"


def test_repeated_forks_keep_both_input_slots_without_their_product():
    depth = 8
    merges = "".join(f"const x{i + 1} = merge(x{i}, x{i});" for i in range(depth))
    index, paths = analyze(f"const x0 = seed();{merges} print(x{depth});")
    assert len(paths) <= 2 * depth
    assert all(p.calls[-1] == index.by_api["print"][0] for p in paths)
    slots = {
        (at, slot)
        for path in paths
        for at, slot in zip(path.calls[1:], path.slots, strict=True)
    }
    assert all(
        (at, slot) in slots for at in index.by_api["merge"] for slot in ("arg0", "arg1")
    )
