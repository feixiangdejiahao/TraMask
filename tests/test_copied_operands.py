"""Only a unique, syntax-preserving copy may identify an edit in a client."""

import pytest

from eviweave.behavior_paths import Uses
from eviweave.open_paths import request, resolve
from tests.path_fixtures import call_sites


def bind(suffix, expr, before, after="other"):
    programs = [
        dict(
            id=label,
            label=label,
            name="client",
            kind="direct_script",
            path="/app/a." + suffix,
            text=text,
        )
        for label, text in [
            ("U1", f'consume("字", {expr})'),
            ("X1", 'consume("字", other)'),
        ]
    ]
    ws = {"indices": [0], "neighbors": [1], "uses": programs}
    index = Uses(ws, programs, call_sites(programs), [], "consume", {})
    _, anchors = request(index, "consume", [])
    proposal = {
        "target": "U1.1",
        "source": "X1.1",
        "role": "arg1",
        "keep": "Keep the first argument.",
        "control": "Use the original input.",
        "variant": "Change the second input.",
        "read": "Measure the return.",
        "delta": {"before": before, "after": after, "observer": "consume result"},
    }
    return resolve(index, anchors, proposal)


@pytest.mark.parametrize(
    "suffix,expr,selected,copy",
    [
        ("ts", "{key: [\n  {x: 1,},\n]}", "[\n  {x: 1,},\n]", "[{x:1}]"),
        (
            "ts",
            "() => {\n throw new Error('bad')\n}",
            "() => {\n throw new Error('bad')\n}",
            "()=>{throw new Error('bad')}",
        ),
        (
            "go",
            "&Box{\n N: []int{2,},\n}",
            "&Box{\n N: []int{2,},\n}",
            "&Box{N:[]int{2}}",
        ),
        ("ts", "{x: 1}", "{x: 1}", "{x:1},"),
        ("ts", "(x,) => f(x,)", "(x,) => f(x,)", "(x)=>f(x)"),
        ("py", "(1, 2,)", "(1, 2,)", "(1,2)"),
        ("rs", "(1, 2,)", "(1, 2,)", "(1,2)"),
        ("rs", "Box { n: f(2,), }", "Box { n: f(2,), }", "Box{n:f(2)}"),
        ("py", "{'x': [1, 2,],}", "{'x': [1, 2,],}", "{'x':[1,2]}"),
    ],
)
def test_recover_source_bytes_and_identity(suffix, expr, selected, copy):
    edit, _ = bind(suffix, expr, copy)
    original, _ = bind(suffix, expr, selected)
    assert edit == original
    raw = f'consume("字", {expr})'.encode()
    assert edit.delta.before == selected
    assert raw[slice(*edit.delta.span)] == selected.encode()
    assert edit.delta.after == "other"


@pytest.mark.parametrize(
    "suffix,expr,copy",
    [
        ("ts", "[{x: 1}, {x:1}]", "{x:1}"),
        ("ts", "{x:'a  b'}", "{x:'a b'}"),
        ("ts", "`expect(1).toBe(1)`", "expect(1).toBe(1)"),
        ("ts", "[/* note */ 1]", "/* note */"),
        ("ts", "[1,,]", "[1]"),
        ("ts", "() => { return\n 1 }", "()=>{return 1}"),
        ("ts", "{x:1}", "x:1"),
        ("ts", "{x:1}", "{x:1"),
        ("ts", "{x:1}", '"字"'),
        ("rs", "(x,)", "(x)"),
        ("py", "(x,)", "(x)"),
        ("py", "['a b']", "['ab']"),
    ],
)
def test_reject_ambiguous_or_different_syntax(suffix, expr, copy):
    assert isinstance(bind(suffix, expr, copy), str)


def test_reject_format_only_change():
    assert bind("ts", "{x:1,}", "{x:1}", "{ x: 1 }") == "identical operand or action"
