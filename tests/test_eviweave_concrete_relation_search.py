import hashlib

from eviweave.anchors import _parser
from eviweave.normalized_literal_transfer import (
    changed_normalizations,
    literal_transfer_pairs,
)
from eviweave.sibling_default_calls import default_crossings
from eviweave.source_parameter_relations import _nodes
from eviweave.test_double_shapes import double_shape_offers


def source(path, text):
    return {
        "path": path,
        "text": text,
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


def material(sid, s):
    size = len(s["text"].encode())
    return dict(s, id=sid, source=sid, ranges=[[0, size]], body_range=[0, size])


def patch_for(*paths):
    return "\n".join(f"+++ b/{p}\n@@ -0,0 +1,1 @@\n+line" for p in paths)


def test_double_location_requires_real_read_and_real_field_write():
    a = source(
        "/app/validation.js",
        """const Host = require('./host');
const h = new Host();
h.channel = { snapshot() { return {units: 2, label: 'sample'} } };
check(h.finish());
""",
    )
    def run(body, install="this.channel = new Channel()"):
        host = source("/app/host.js", "const Channel = require('./channel');\n"
                      "class Host { open() {" + install + "} "
                      "finish() { const v = this.channel.snapshot(); return v.label } }")
        provider = source("/app/channel.js", body)
        src = {"a": a, "host": host, "provider": provider}
        return list(
            double_shape_offers(
                [material("a", a)],
                src,
                {v["path"]: v["sha256"] for v in src.values()},
                patch_for("host.js", "channel.js"),
            )
        )

    original = (
        "class Channel { setLabel(x){ this.label=x } snapshot(){ return {units: 2} } }"
    )
    (hit,) = run(original)
    assert (hit["operation"], hit["field"], hit["writers"]) == (
        "snapshot",
        "label",
        ["setLabel"],
    )
    assert not run(original.replace("this.label=x", "this.note=x"))
    assert not run(
        original.replace("return {units: 2}", "return {units: 2, label:this.label}")
    )
    assert not run(original.replace("return {units: 2}", "return {...other, units: 2}"))
    assert not run(original, "this.other = new Channel()")
    assert not run(original, "this.channel = new Other()")
    assert run(original, "use(Channel.open(), value => { this.channel = value; })")
    assert not run(original, "use(Channel.open(), value => { this.channel = somethingElse; })")


def test_spelling_transfer_keeps_interface_and_literal_observation():
    impl = source(
        "/app/core.ts",
        "export function render(input,cfg) { return input.toUpperCase() === 'NODE' }",
    )
    wrapper = """import {render as base} from './core.js';
const show=(value, cfg={})=>base(value,{...cfg, flavor: 'one'});
"""
    a = source("/app/a.ts", wrapper + "show('node', {mode:'keep'});")

    def run(tail, fixed="one"):
        b = source("/app/b.ts", wrapper.replace("'one'", repr(fixed)) + tail)
        src = {"a": a, "b": b, "impl": impl}
        submitted = {s["path"]: s["sha256"] for s in src.values()}
        targets = changed_normalizations(src, submitted, patch_for("core.ts"))
        assert targets == {("toUpperCase", "NODE")}
        return literal_transfer_pairs(
            [material("a", a)], [material("b", b)], src, submitted, targets
        )

    assert run("expect(show('alpha', {mode:'caps'})).toBe('ALPHA');") == [
        ("a", "b", "mode", "keep", "caps", "NODE", "toUpperCase")
    ]
    assert not run(
        "{const show=unrelated; expect(show('alpha', {mode:'caps'})).toBe('ALPHA');}"
    )
    assert not run("expect(show('alpha', {mode:'caps'})).toBe('OTHER');")
    assert not run("expect(show('alpha', {mode:'caps'})).toBe('ALPHA');", "two")


def test_sibling_default_reuses_same_concrete_input_and_proven_method_default():
    def run(right, default="={}"):
        a = source(
            "/app/a.ts",
            f"h.store({{version: '1'}}).read({{id:4}}); h.verify().read({{id:{right}}});",
        )
        b = source(
            "/app/b.ts",
            f"class Host {{ store(opts: any{default}) {{ return create(opts); }} }}",
        )

        def nodes(s):
            return list(_nodes(_parser(".ts").parse(s["text"].encode()).root_node))

        def bounds(n):
            return [n.start_byte, n.end_byte]

        m = next(n for n in nodes(b) if n.type == "method_definition")
        calls = [
            {
                "range": bounds(n),
                "method": n.child_by_field_name("function")
                .child_by_field_name("property")
                .text.decode(),
            }
            for n in nodes(a)
            if n.type == "call_expression"
            and n.child_by_field_name("function").type == "member_expression"
            and n.child_by_field_name("function").child_by_field_name("object").text
            == b"h"
        ]
        link = {
            "source": "a",
            "A": "a",
            "receiver_method_roots": [
                {"name": "store", "source": "b", "range": bounds(m)}
            ],
            "calls": calls,
        }
        return list(default_crossings(link, {"a": a, "b": b}, {}))

    (hit,) = run(4)
    assert (hit["method"], hit["sibling"], hit["observer"]) == (
        "store",
        "verify",
        "read",
    )
    assert not run(3)
    assert not run(4, "")
