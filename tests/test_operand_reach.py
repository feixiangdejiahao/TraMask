"""An author's declared input and a named operation are insufficient evidence."""

import pytest

from tests.path_fixtures import proposals
from tests.test_checkpoint_reach import measured
from tests.test_operand_paths import edits
from tests.test_path_reach import GUARDED, NORMAL, STREAM

CALC = """
def build(source, *, count):
    return range(source, source + count)

def observe(changed, point):
    n = point('input', None, 5 if changed else 2)
    seq = point.run('operation', None, lambda: point.call(None, build, 10, count=n))
    return point.run('read', None, lambda: [value for value in seq])
"""


def count_path():
    # A named input is part of the path even when the snippet itself is absent.
    return {
        "kind": "input",
        "origin": "program",
        "slot": "count",
        "edit": {"before": "2", "after": "5"},
        "at": {"receiver": None},
        "decision": {"subject": None, "operation": "build", "exit": "observation"},
    }


def test_literal_change_is_not_any_contrast_or_an_author_declaration():
    path = count_path()
    assert measured(path, CALC)["reached"]
    for code in (
        CALC.replace("5 if", "3 if"),
        CALC.replace("count=n", "count=2"),
        CALC.replace("10, count=n", "n, count=2"),
    ):
        trace = measured(path, code)
        assert "transferred:wrong_operand" in trace["issues"] and not trace["reached"]


@pytest.mark.parametrize(
    "read",
    [
        "None",
        "[]",
        "[n]",
        "list(range(n))",
        "(seq, None)[1]",
        "seq is not None",
        "n if seq else None",
        "seq and None",
    ],
)
def test_direct_read_must_use_the_named_operation_result(read):
    trace = measured(count_path(), CALC.replace("[value for value in seq]", read))
    assert not trace["reached"] and "original:unread_result" in trace["issues"]


def test_result_projection_is_tied_to_the_saved_binding_and_field():
    path = proposals(
        "r=process(True,False)\nprint(r.value)",
        "process(False,True)",
        issue="process",
        suffix="py",
    )[0]["path"]
    code = """
class R:
    other = None
    hits = 0
    @property
    def value(self):
        self.hits += 1
        return self.hits

def process(n, option):
    return R()

def observe(changed, point):
    n = point('input', None, not changed)
    out = point.run('operation', None, lambda: point.call(None, process, n, False))
    return point.run('read', None, lambda: out.value)
"""
    trace = measured(path, code)
    assert trace["reached"]
    assert [p["fact"] for p in trace["points"] if p["stage"] == "read"] == [1, 1]
    for read in (
        "out.other",
        "out and None",
        "out.value and None",
        "(out.value, None)[1]",
    ):
        assert not measured(path, code.replace("out.value", read))["reached"]
    unbound = dict(path, edit={"before": "x", "after": "y"})
    del unbound["operand"]
    assert measured(unbound, code)["reached"]
    assert not measured(unbound, code.replace("out.value", "out.other"))["reached"]


def test_nested_change_targets_its_exact_path_in_the_actual_argument():
    path = edits()[0]["path"]
    assert path["operand"] == {"index": 0, "fields": ["payload", "rate"]}
    code = """
class Result:
    def __init__(self, data, meta):
        self.data, self.meta = data, meta

class Codec:
    def convert(self, data, n):
        return Result(data['payload'], n)

def observe(changed, point):
    owner = Codec()
    rate = point("input", owner, 0 if changed else 1)
    item = {"rate": rate, "payload": {"rate": rate}}
    out = point.run("operation", owner, lambda: point.invoke(owner, "convert", item, 5))
    return point.run("read", owner, lambda: (out.data, out.meta))
"""
    assert measured(path, code)["reached"]
    assert not measured(path, code.replace(", out.meta", ""))["reached"]
    wrong = code.replace('"payload": {"rate": rate}', '"payload": {"rate": 1}')
    assert "transferred:wrong_operand" in measured(path, wrong)["issues"]


def test_javascript_must_use_the_correct_option_and_result():
    host = "const r=calculate(1,{flag:true,n:55}); console.log(r.value);"
    donor = "calculate(2,{flag:false}); calculate(2,{flag:true});"
    path = next(
        r["path"]
        for r in proposals(host, donor, issue="calculate flag")
        if r["path"]["edit"]["after"] == "false"
    )
    assert path["operand"] == {"index": 1, "fields": ["flag"]}
    code = """
function calculate(n, opts) {return {value:opts.flag};}
async function observe(changed, point) {
    const flag = point("input", null, !changed);
    const out = point.run("operation", null, () => point.call(null, calculate, 1, {flag}));
    return point.run("read", null, () => out.value);
}
"""
    assert measured(path, code, "row.js")["reached"]
    for broken in [
        code.replace("1, {flag}", "1, {flag:true}"),
        code.replace("1, {flag}", "{flag}, {}"),
        code.replace("out.value", "flag"),
        code.replace("out.value", "null"),
        code.replace("out.value", "out.other"),
        code.replace("out.value", "out.value && null"),
    ]:
        assert not measured(path, broken, "row.js")["reached"]


def test_iterator_identity_not_just_owner_and_count():
    path = next(
        r["path"]
        for r in proposals(NORMAL, GUARDED, suffix="py")
        if r["path"]["slot"] == "exit_read"
    )
    bad = STREAM.replace(
        "return list(point.items(owner, point.invoke(owner, 'parse'), 'returned'))",
        "ignored = point.invoke(owner, 'parse')\n        return list(point.items(owner, owner.data, 'returned'))",
    )
    assert measured(path, STREAM)["reached"]
    trace = measured(path, bad)
    assert not trace["reached"] and "original:wrong_return_source" in trace["issues"]
    for read in ("None", "owner.data", "other.closed", "owner.closed or None"):
        body = STREAM.replace("    payload =", "    other = Channel([])\n    payload =")
        trace = measured(path, body.replace("lambda: owner.closed", f"lambda: {read}"))
        assert not trace["reached"]
        assert {"original:unread_exit_fields", "transferred:unread_exit_fields"} <= set(
            trace["issues"]
        )


def test_async_iterator_cannot_be_substituted_on_successful_exit():
    path = {
        "origin": "program",
        "kind": "exit",
        "at": {"receiver": 0},
        "slot": "exit_read",
        "decision": {
            "operation": "parse",
            "subject": ["U1", 0],
            "exit": "normal_or_exception_before_cleanup",
        },
        "requirements": {"exhaust": True, "min_returned": 1, "exit_fields": ["n"]},
    }
    code = """
async function observe(changed, point) {
    const owner = {async *parse() { yield this.n; }};
    owner.n = point("input", owner, changed ? 2 : 1);
    await point.run("operation", owner, async () => {
        const results = point.invoke(owner, "parse");
        for await (const item of point.items(owner, results, "returned")) {}
    });
    return point.run("read", owner, () => owner.n);
}
"""
    assert measured(path, code, "row.js")["reached"]
    wrong = measured(path, code.replace("() => owner.n", "() => null"), "row.js")
    assert "original:unread_exit_fields" in wrong["issues"]
    same_values = code.replace(
        'owner, results, "returned"', 'owner, owner.parse(), "returned"'
    )
    bad = measured(path, same_values, "row.js")
    assert not bad["reached"] and "original:wrong_return_source" in bad["issues"]


def test_async_projection_must_read_the_live_return():
    path = dict(count_path(), operand={"index": 0}, slot="arg0")
    code = """
async function build(n) { return {n}; }
async function observe(changed, point) {
    const n = point("input", null, changed ? 5 : 2);
    const out = await point.run("operation", null, () => point.call(null, build, n));
    return point.run("read", null, () => out.n + 1);
}
"""
    assert measured(path, code, "row.js")["reached"]
    for broken in (
        code.replace("out.n + 1", "false ? out.n : n"),
        code.replace("const out =", "let out =").replace(
            "return point.run", "out = {n}; return point.run"
        ),
        code.replace("build, n", "build, 2"),
    ):
        assert not measured(path, broken, "row.js")["reached"]


def test_whole_result_requires_materialization_or_the_real_return():
    path = dict(count_path(), whole_result=True)
    sequence = "[value for value in seq]"
    stream = CALC.replace("return range", "yield from range")
    for read in [sequence, "list(seq)", "tuple(seq)"]:
        assert measured(path, stream.replace(sequence, read))["reached"]
    values = CALC.replace(
        "return range(source, source + count)", "return [source] * count"
    )
    assert measured(path, values.replace(sequence, "seq"))["reached"]
    for read in ["seq.start", "len(seq)", "seq[0]"]:
        assert (
            "original:unread_result"
            in measured(path, CALC.replace(sequence, read))["issues"]
        )
    for read in ["seq", "[None for v in seq]", "[v for v in seq if v < 11]"]:
        assert (
            "original:unread_result"
            in measured(path, stream.replace(sequence, read))["issues"]
        )


def test_javascript_whole_result_preserves_each_element():
    path = dict(count_path(), operand={"index": 0}, slot="arg0", whole_result=True)
    code = """
function* build(n) {yield n; yield n + 1;}
async function observe(changed, point) {
    const n = point("input", null, changed ? 5 : 2);
    const seq = point.run("operation", null, () => point.call(null, build, n));
    return point.run("read", null, () => [...seq]);
}
"""
    assert measured(path, code, "row.js")["reached"]
    assert measured(path, code.replace("[...seq]", "Array.from(seq)"), "row.js")[
        "reached"
    ]
    for read in ["seq", "[0, ...seq]", "Array.from(seq, () => null)"]:
        trace = measured(path, code.replace("[...seq]", read), "row.js")
        assert not trace["reached"] and "original:unread_result" in trace["issues"]
    lazy = code.replace("function* build", "async function* build")
    assert not measured(path, lazy.replace("[...seq]", "Array.from(seq)"), "row.js")[
        "reached"
    ]
