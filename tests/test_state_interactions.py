"""Actual parser and small collection with an independently observed state."""

import runpy

import pytest

from eviweave.behavior_paths import Uses
from eviweave.consumption import consumption_paths
from eviweave.state_interactions import state_interactions
from tests.path_fixtures import call_sites, proposals

PY_SOURCE = """class Register:
    def __init__(self):
        self.ports = []

    def mark(self, key):
        self.ports.append(key)

    def contents(self):
        return tuple(self.ports)
"""


def client(key):
    return f"""from port import Register
r = Register()
r.mark('{key}')
print(r.contents())
"""


def cross(uses, source=PY_SOURCE, suffix="py"):
    programs = [
        {
            "label": f"U{n}",
            "path": f"/lib/client{n}.{suffix}",
            "kind": "direct_script",
            "text": t,
        }
        for n, t in enumerate(uses, 1)
    ]
    index = Uses(
        {"uses": programs, "indices": list(range(len(programs))), "neighbors": []},
        programs,
        call_sites(programs),
        (),
        "",
        {},
    )
    paths = tuple(consumption_paths(index))
    candidates = state_interactions(
        index, paths, sources=[(f"/lib/port.{suffix}", source.encode())]
    )
    return index, list(candidates)


def test_only_the_new_effect_crosses_a_fresh_instance(tmp_path):
    i, edits = cross([client("left"), client("right")])
    assert len(edits) == 2
    a, b = edits
    assert a.kind == "state"
    assert i.call(a.consumer) == "r.contents()"
    assert i.call(a.donor) == a.delta.after == "r.mark('right')"
    assert b.delta.after == "r.mark('left')"
    assert dict(a.requirements) == {
        "member_field": "ports",
        "member_values": [["left"], ["left", "right"]],
        "member_ordered": True,
    }
    assert [i.call(c) for c in a.window][:3] == [
        "Register()",
        "r.mark('left')",
        "r.contents()",
    ]
    script = tmp_path / "demo.py"
    script.write_text(
        PY_SOURCE
        + f"""
r=Register()
{i.call(a.window[1])}
before=r.contents()
{a.delta.after}
after=r.contents()
"""
    )
    observed = runpy.run_path(script)
    assert observed["before"] == ("left",)
    assert observed["after"] == ("left", "right")


def test_supplementary_client_can_donate_but_cannot_host():
    (choice,) = proposals(
        client("a"),
        client("b"),
        suffix="py",
        sources=[("/app/port.py", PY_SOURCE.encode())],
    )
    assert (choice["host"], choice["donor"]) == ("U1", "X1")
    assert choice["path"]["requirements"]["member_values"] == [["a"], ["a", "b"]]


@pytest.mark.parametrize(
    "alter",
    [
        "r = Register()",
        "r.reset()",
        "r.ports = []",
        "alias = r\nalias.ports.clear()",
        "if False:\n    r.reset()",
    ],
)
def test_reset_and_aliases_block_the_transfer(alter):
    host = client("left").replace("print", alter + "\nprint")
    assert not cross([host, client("right")])[1]


@pytest.mark.parametrize(
    "read",
    [
        "print(r.ports.clear(), r.contents())",
        "copy = r\nprint(copy.ports.pop(), r.contents())",
        "print(r.contents(r.ports.clear()))",
    ],
)
def test_earlier_argument_evaluation_can_erase_the_member(read):
    host = client("left").replace("print(r.contents())", read)
    source = PY_SOURCE.replace("contents(self)", "contents(self, ignored=None)")
    assert not cross([host, client("right")], source)[1]


@pytest.mark.parametrize(
    "replacement",
    [
        "self.ports = [key]",
        "self.ports.clear(); self.ports.append(key)",
        "if key: self.ports.append(key)",
        "self.ports.append('constant')",
    ],
)
def test_reading_a_previous_receiver_does_not_establish_accumulation(replacement):
    source = PY_SOURCE.replace("self.ports.append(key)", replacement)
    assert not cross([client("a"), client("b")], source)[1]


@pytest.mark.parametrize(
    "body",
    [
        "return 0",
        "_ = self.ports\n        return 0",
        "if True: return 0\n        return tuple(self.ports)",
        "self.ports = []\n        return tuple(self.ports)",
        "snapshot = self.ports\n        snapshot.clear()\n        return tuple(snapshot)",
        "other = self\n        other.ports.clear()\n        return tuple(self.ports)",
        "self.reset()\n        return tuple(self.ports)",
    ],
)
def test_read_must_include_the_accumulated_effect(body):
    source = PY_SOURCE.replace("return tuple(self.ports)", body)
    source += "\n    def reset(self): self.ports = []\n"
    assert not cross([client("a"), client("b")], source)[1]


def test_local_copy_can_still_carry_an_unmodified_collection():
    source = PY_SOURCE.replace(
        "return tuple(self.ports)",
        "snapshot = self.ports\n        return tuple(snapshot)",
    )
    _, edits = cross([client("a"), client("b")], source)
    assert len(edits) == 2 and all(e.assumption is None for e in edits)


def test_list_observations_cover_only_the_actual_sequence():
    a, b = client("a"), client("b")
    assert not cross([a, b.replace("from port", "from elsewhere")])[1]
    ab = a.replace("print", "r.mark('b')\nprint")
    ba = b.replace("print", "r.mark('a')\nprint")
    (remaining,) = cross([a, b, ab])[1]
    assert dict(remaining.requirements)["member_values"][1] == ["b", "a"]
    assert not cross([a, b, ab, ba])[1]
    assert len(cross([a, b, ab.replace("print", "r.mark('a')\nprint")])[1]) == 2


@pytest.mark.parametrize(
    "read",
    [
        "print(len(r.contents()))",
        "print(r.contents()[0])",
        "assert len(r.contents()) == 2",
        "assert r.contents()[0] == 'a'",
    ],
)
def test_partial_read_does_not_cover_members(read):
    a, b = client("a"), client("b")
    partial = a.replace("print(r.contents())", "r.mark('b')\n" + read)
    assert len(cross([a, b, partial])[1]) == 2


def test_different_setup_or_dead_call_does_not_settle_the_joint_read():
    a, b = client("a"), client("b")
    source = PY_SOURCE.replace("__init__(self)", "__init__(self, mode=True)").replace(
        "contents(self)", "contents(self, verbose=False)"
    )
    both = a.replace("print", "r.mark('b')\nprint")
    for alternative in (
        both.replace("Register()", "Register(mode=False)"),
        both.replace("contents()", "contents(verbose=True)"),
        "if False:\n    " + both.replace("\n", "\n    "),
        both.replace("print", "raise ValueError()\nprint"),
    ):
        assert len(cross([a, b, alternative], source)[1]) == 2


def test_dead_writes_do_not_supply_the_donor():
    dead = "if False:\n    if True:\n        " + client("b").replace("\n", "\n        ")
    assert not cross([client("a"), dead])[1]


TS_SOURCE = """export default class Record {
  private fields: string[] = []
  enable(...names: string[]) { this.fields.push(...names); }
  describe(x: Item) { return report(x, this); }
  decode(x: string) { return parse(x); }
}"""


def keyed(key):
    return f"""import Record from './port.js'
const obj = new Record()
obj.enable('{key}')
const rec = obj.decode(obj.describe(item))
console.log(rec.{key})
"""


def test_distinct_projected_keys_survive_the_whole_consumption_route():
    a, b = keyed("x"), keyed("y")
    i, edits = cross([a, b], TS_SOURCE, "ts")
    assert len(edits) == 2
    e = edits[0]
    assert e.delta.after == "obj.enable('y')"
    assert i.call(e.consumer) == "obj.describe(item)"
    assert [i.call(c) for c in e.window][-1] == "obj.decode(obj.describe(item))"
    assert "describe" in e.read and "decode" in e.read
    assert e.assumption and "fields" in e.assumption
    assert not cross([a, b.replace("rec.y", "rec.x")], TS_SOURCE, "ts")[1]
    partial = b.replace("enable('y')", "enable('x', 'y')")
    other = partial.replace("rec.y", "rec.x")
    assert len(cross([a, b, partial, other], TS_SOURCE, "ts")[1]) == 2
    complete = partial.replace("rec.y", "rec.x, rec.y")
    (remaining,) = cross([a, b, complete], TS_SOURCE, "ts")[1]
    assert dict(remaining.requirements)["member_values"][1] == ["y", "x"]


def test_only_returned_delegation_can_explain_the_keyed_projection():
    inputs = [keyed("x"), keyed("y")]
    for body in (
        "return {x: 1, y: 2, z: this.other};",
        "const unused = report(x, this); return {x: 1, y: 2};",
    ):
        source = TS_SOURCE.replace("return report(x, this);", body)
        assert not cross(inputs, source, "ts")[1]
    source = TS_SOURCE.replace(
        "return report(x, this);", "const result = report(x, this); return result;"
    )
    assert len(cross(inputs, source, "ts")[1]) == 2


def test_only_copies_of_the_original_instance_can_carry_the_action():
    a = client("a").replace("r.mark", "copy = r\ncopy.mark")
    i, edits = cross([a, client("b")])
    first = next(e for e in edits if e.at[0] == "U1")
    assert i.call(first.window[1]) == "copy.mark('a')"
    assert first.delta.after == "r.mark('b')"
    assert not cross([a.replace("copy = r", "copy = Register()"), client("b")])[1]


def test_unparsed_source_cannot_support_a_write():
    i, _ = cross([client("a"), client("b")])
    errors = []
    assert not list(
        state_interactions(
            i, i.routes, sources=[("/lib/port.py", b"class Reg(")], issues=errors
        )
    )
    assert errors == [{"path": "/lib/port.py", "reason": "state_source_parse_error"}]


def test_set_membership_and_type_annotated_arguments():
    src = (
        PY_SOURCE.replace("ports = []", "ports = set()")
        .replace(".append(", ".add(")
        .replace("self, key", "self, key: str")
    )
    a, b = client("left"), client("right")
    _, edits = cross([a, b], src)
    assert len(edits) == 2 and not dict(edits[0].requirements)["member_ordered"]
    both = a.replace("print", "r.mark('right')\nprint")
    assert not cross([a, b, both], src)[1]
    assert (
        len(cross([a, b, both.replace("print", "r.mark('extra')\nprint")], src)[1]) == 2
    )
