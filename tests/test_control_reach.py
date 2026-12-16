"""Reachability is shared by call indices, condition evidence and model anchors."""

import ast
from textwrap import indent

import pytest

from eviweave.behavior_paths import Uses
from eviweave.input_bindings import input_bindings
from eviweave.open_paths import _card
from eviweave.reference_observations import _span_fn
from tests.path_fixtures import call_sites, proposals, rank_paths
from tests.test_role_materials import catalog


@pytest.mark.parametrize(
    "suffix, code",
    [
        ("py", "if False: dead()\nelif True: live()\nelse: dead()"),
        (
            "py",
            "False and dead() and dead()\nTrue or dead()\nlive() if not False else dead()",
        ),
        (
            "py",
            "def run(t):\n    if t: return live()\n    else: raise error()\n    dead()",
        ),
        ("py", "if [] or () or {} or '''''': dead()\nelse: live()"),
        ("py", "if '\\\n': dead()\nif r'\\\n': live()\nelse: dead()"),
        ("py", "if False == True: dead()\nif 1 is None: dead()\nelse: live()"),
        ("py", "if 0x0 or 0.00 or 1 == 2: dead()\nelif -1 < 0: live()\nelse: dead()"),
        ("py", "for x in ([]): dead()\nelse: live()\nfor y in (0,): live()"),
        ("py", "for x in b'': dead()\nfor y in [*items]: live()"),
        ("py", "[dead() for x in live() if False for y in dead()]"),
        ("py", "live(dead() for x in () if dead())"),
        ("py", "if [*items]: live()\nelse: live()\nif [0]: live()\nelse: dead()"),
        ("py", "if {**d} or x == 2: live()\nelse: live()\nif 0e3: dead()"),
        ("js", "if ([]) live(); else dead(); if ({}) live(); else dead();"),
        ("ts", "if ([]) live(); else dead(); if ({}) live(); else dead();"),
        ("ts", "if (false) {dead()} else live(); while (false) dead()"),
        ("ts", "false && dead() && dead(); true || dead(); !true ? dead() : live()"),
        ("ts", "function run(t) { if (t) return live(); else throw error(); dead(); }"),
        (
            "ts",
            "function run() { return helper(); dead(); function helper() { live() } }",
        ),
        ("ts", "for (; false; dead()) dead(); if (unknown) live()"),
        ("js", "function run(){throw error(); dead();} live()"),
    ],
)
def test_dead_calls_are_absent_without_renumbering_live_anchors(suffix, code):
    index = catalog(("U1", "direct_script", code), issue="", path="/test." + suffix)
    original = index.sites[0]["sites"]
    expected = [("U1", j) for j, c in enumerate(original) if c["api"] != "dead"]
    assert any(c["api"] == "dead" for c in original)
    assert any(c["api"] == "live" for c in original)
    assert list(index.calls) == list(index.events) == index.by_label["U1"] == expected
    _, anchors = _card(index, "U1")
    assert set(anchors) == {f"U1.{j + 1}" for _, j in expected}
    assert all(index.reachable(at) for at in expected)


@pytest.mark.parametrize(
    "suffix, code",
    [
        ("py", "r=make()\nif False: drop(r)\ny=submit(r)\nif False: print(y.name)"),
        (
            "ts",
            "const r=make(); if(false) drop(r); const y=submit(r); if(false) print(y.name)",
        ),
    ],
)
def test_dead_read_cannot_supply_a_consumer_or_an_observation(suffix, code):
    index = catalog(("U1", "direct_script", code), issue="", path="/test." + suffix)
    start, end = index.by_label["U1"]
    assert index.events[start]["consumers"] == [
        {"call": end[1], "slot": "arg0", "kind": "direct"}
    ]
    assert index.events[end]["reads"] == []
    assert all(index.reachable(at) for path in index.routes for at in path.calls)


@pytest.mark.parametrize("guard", ["if False", "if 1 == 2", "for _ in []"])
def test_dead_joint_input_is_neither_a_host_nor_a_supplier(guard):
    header = "from pkg.policy import accept\n"
    host = "r = accept(True, False)\nprint(r)"
    donor = "r = accept(False, True)\nprint(r)"
    sources = [("/app/pkg/policy.py", b"def accept(x,y): return 2 if x and y else 0")]
    assert proposals(header + host, header + donor, suffix="py", sources=sources)
    for left, right in ((host, donor), (donor, host)):
        dead = header + guard + ":\n" + indent(left, "    ")
        assert not proposals(dead, header + right, suffix="py", sources=sources)
        assert not proposals(header + right, dead, suffix="py", sources=sources)
        idx = catalog(("U1", "direct_script", dead), issue="", path="/test.py")
        assert not _card(idx, "U1")[1]


def test_indented_method_preserves_declaration_and_consumer_in_original_ranges():
    def method(text):
        return "def test(self):\n" + indent("from pkg import build\n" + text, "    ")

    for margin in ("", "    "):
        host = indent(
            method('obj=build("λ", extra=True)\nv=submit(obj)\nprint(v.name)'), margin
        )
        donor = indent(method('obj=build("λ")'), margin)
        issues = []
        rows = proposals(
            host,
            donor,
            suffix="py",
            issues=issues,
            sources=[("/app/pkg.py", b"def build(key, extra=False): return key")],
        )
        assert issues == []
        (row,) = rows
        assert row["path"]["decision"]["consumer"] == "submit"
        assert "extra=True" in row["variant"]


def test_invalid_fragment_is_reported_once_across_all_analyses():
    text = "from pkg import build\nobj=build('x', extra=True)\ninvalid(a=1, 2)\n"
    program = {
        "id": "broken",
        "text": text,
        "path": "/app/test.py",
        "ranges": [[0, len(text.encode())]],
        "parts": [],
    }
    issues = []
    rank_paths(
        [program],
        call_sites([program]),
        issues=issues,
        sources=[("/app/pkg.py", b"def build(key, extra=False): return key")],
    )
    (problem,) = issues
    assert (problem["program"], problem["kind"], problem["line"]) == (
        "broken",
        "binding_parse_error",
        3,
    )


@pytest.mark.parametrize("decorator", ["", '@decorate("λ")\n    @other\n'])
def test_jump_in_first_slice_does_not_hide_a_recovered_method(decorator):
    uses = []
    for label, operand in (("U1", ", extra=True"), ("X1", "")):
        parts = [
            "from pkg import build",
            "def helper():\n    return 111",
            decorator
            + f'    def test(self):\n        obj=build("λ"{operand})\n        print(obj)',
        ]
        uses.append(
            {
                "id": label,
                "label": label,
                "path": "/app/demo.py",
                "kind": "formal_test",
                "ranges": [
                    [start, start + len(part.encode())]
                    for start, part in zip((0, 100, 200), parts, strict=True)
                ],
                "text": "\n".join(parts),
            }
        )
    workspace = {"indices": [0], "neighbors": [1], "uses": uses}
    index = Uses(workspace, uses, call_sites(uses), [], "", {})
    (choice,) = input_bindings(
        index, [("/app/pkg.py", b"def build(key, extra=False): return key")]
    )
    assert choice["default"]["value"] == "False"
    assert not index.issues
    span = _span_fn(uses[0]["text"])
    for call in ast.walk(index.python_tree("U1")):
        if isinstance(call, ast.Call):
            at = index.location["U1", tuple(span(call))]
            assert index.reachable(at)
