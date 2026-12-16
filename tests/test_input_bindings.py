"""A candidate source is bound to an input coordinate, not a textual mention."""

import json

import pytest

from eviweave.behavior_paths import Uses
from eviweave.input_bindings import input_bindings
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile


def extract(first, second, definitions=(), ext="ts"):
    uses = [
        {"id": label, "label": label, "path": f"/app/{label}.{ext}", "text": text}
        for label, text in (("U1", first), ("X1", second))
    ]
    sites = [operation_sites(program_profile(p)) for p in uses]
    ws = {"indices": [0], "neighbors": [1], "uses": uses}
    sources = [(name, text.encode()) for name, text in definitions]
    index = Uses(ws, uses, sites, [], "", {})
    facts = input_bindings(index, sources)
    assert facts == json.loads(json.dumps(facts))
    return facts


def test_operation_input_is_fixed_while_the_override_origin_changes():
    a = "route({step: 3, task: {step: 3, kind: 'x'}})"
    b = "route({step: 7, kind:'y'})"
    (fact,) = extract(a, b)
    assert fact["explicit"] == fact["outer"]["value"] == "3"
    assert fact["witness"]["label"] == "X1"
    assert fact["witness"]["value"] == "7"
    assert a[slice(*fact["owner_range"])] == "{step: 3, kind: 'x'}"
    assert b[slice(*fact["witness"]["owner_range"])] == "{step: 7, kind:'y'}"


def test_data_table_preserves_the_enclosing_instance_and_utf8_positions():
    a = """const table = [
        <Row name="β" size={7}><Part size={2}><Id/></Part></Row>,
        <Row size={3}><Part size={3}><Id/></Part></Row>,
    ]
    for (const row of table) { emit(row) }"""
    rows = extract(a, "emit(<Part size={11}><Id/></Part>)", ext="tsx")
    assert [(r["outer"]["value"], r["explicit"]) for r in rows] == [
        ("7", "2"),
        ("3", "3"),
    ]
    assert all(r["witness"]["label"] == "X1" for r in rows)
    assert a.encode()[slice(*rows[0]["field_range"])] == b"size={2}"
    assert all(
        "witness" not in r
        for r in extract(a, "emit(<Part size={11}><Text/></Part>)", ext="tsx")
    )


@pytest.mark.parametrize(
    "source",
    [
        "route({step:2, item:{step:2,...extra}})",
        "route({step:2, item:{step:2, 'step':3}})",
        "route({step:2, item:{step:2, [dynamic]:3}})",
        "route({a:{step:2}, b:{step:2}})",
        "route({step:2, item:other({step:2})})",
    ],
)
def test_spreads_siblings_and_other_consumers_are_not_shared_bindings(source):
    assert extract(source, "route({step:4})") == []


def test_python_keyword_and_mapping_have_distinct_origins():
    defs = [("worker.py", "def process(row, *, reset: bool = True): pass")]
    prelude = "from worker import process\n"
    (direct,) = extract(
        prelude + "process(row, reset=False)", prelude + "process(row)", defs, "py"
    )
    assert direct["default"]["value"] == "True" and direct["explicit"] == "False"
    assert direct["witness"]["value"] is None
    (field,) = extract('process({"reset":False})', "process({})", defs, "py")
    assert "default" not in field
    (nested,) = extract(
        'process({"reset": False, "item": {"reset": True}})',
        'process({"reset": False})',
        defs,
        "py",
    )
    assert nested["outer"]["value"] == "False" and "default" not in nested


def test_follow_the_forwarded_operand_and_renamed_formal():
    wrapper = """import {openScope} from "./runtime.js"
        function configure(name, options) {
          // mentioning options here does not write it
          return openScope(options)
        }"""
    a = wrapper + '\nconfigure(name, {mode: "slow", storage, limit: 7})'
    b = wrapper + "\nconfigure(name, {storage, limit:7})"
    impl = 'export function openScope({mode: kind = "fast"}) {}'
    (fact,) = extract(a, b, [("/app/runtime.ts", impl)])
    assert fact["api"] == "configure" and fact["slot"] == "arg1"
    assert fact["default"] == {
        "api": "openScope",
        "slot": "arg0",
        "line": 1,
        "value": '"fast"',
        "path": "/app/runtime.ts",
    }
    (other,) = extract(a, b, [("/app/not_runtime.ts", impl)])
    assert "default" not in other


@pytest.mark.parametrize(
    "declaration",
    [
        "function route(x,{active=true}) {}",
        "function route({active = dynamic}) {}",
        "function other({active=true}) {}",
        "// function route({active=true}) {}",
        "function route({active=true}) {} function route({active}) {}",
    ],
)
def test_omission_is_recorded_without_an_ambiguous_or_unrelated_default(declaration):
    prelude = "import {route} from './lib.js';"
    (fact,) = extract(
        prelude + "route({active:false})",
        prelude + "route({})",
        [("/app/lib.ts", declaration)],
    )
    assert fact["witness"]["value"] is None and "default" not in fact


def test_method_on_unknown_receiver_does_not_take_a_function_default():
    (fact,) = extract(
        "client.send(x, fast=True)",
        "client.send(x)",
        [("lib.py", "def send(x, fast=False): pass")],
        "py",
    )
    assert "default" not in fact


def test_omission_does_not_change_a_second_input_or_erase_string_content():
    host = 'build(name, {memo: "a b", extra: true})'
    assert extract(host, 'build(other, {memo:"a b"})') == []
    assert extract(host, 'build(name, {memo:"ab"})') == []
    assert extract(host, 'build(name, {memo:"a b", ...others})') == []


@pytest.fixture
def bound_switch():
    return extract(
        'import {start} from "./lib.js"; start(user, {storage, enabled:false, note:"a b"});',
        'import {start} from "./lib.js"; start(user, {storage, note:"a b"});',
        [("/app/lib.ts", "export function start(user, {enabled = true}) {}")],
    )


def test_default_and_explicit_values_are_evidence_for_separate_choices(bound_switch):
    (choice,) = bound_switch
    assert choice["default"]["value"] == "true"
    assert choice["explicit"] == "false"
    assert choice["witness"]["label"] == "X1"


def test_named_setup_ambiguity_defeats_release():
    records = extract(
        "start({enabled:false}); start({enabled:false})",
        "start({});",
        [("lib.ts", "function start({enabled = true}) {}")],
    )
    assert len(records) == 2
    assert records[0]["call"] != records[1]["call"]


def test_python_import_identifies_module_before_matching_function():
    prelude = "from library import route as go\n"

    def bindings(*definitions):
        return extract(prelude + "go(quick=True)", prelude + "go()", definitions, "py")

    irrelevant = ("/app/unrelated.py", "def route(quick=False): pass")
    (row,) = bindings(irrelevant)
    assert "default" not in row
    library = ("/app/lib/library/__init__.py", "def route(quick=False): pass")
    (row,) = bindings(irrelevant, library)
    assert row["default"]["path"] == library[0]
    (ambiguous,) = bindings(library, ("/app/library.py", "def route(quick=True): pass"))
    assert "default" not in ambiguous


def test_import_resolution_uses_correct_function_scope_and_statement_order():
    first = """from a import route
route(quick=True)
from b import route
def inner():
    from c import route
    route(quick=True)
route(quick=True)
"""
    second = first.replace("quick=True", "")
    sources = [
        ("a.py", "def route(quick=False): pass"),
        ("b.py", "def route(quick=True): pass"),
        ("c.py", "def route(quick=4): pass"),
    ]
    rows = extract(first, second, sources, "py")
    assert [r["default"]["path"] for r in rows] == ["a.py", "c.py", "b.py"]


@pytest.mark.parametrize(
    "preamble",
    [
        "from library import route\nroute = other\n",
        "from library import route\ndef example(route):\n    ",
        "from library import route\nclass Client:\n    def example(self):\n        route = self.send\n        ",
        "from library import route\nfrom another import *\n",
        "",
    ],
)
def test_unresolved_python_scope_does_not_supply_a_default(preamble):
    defs = [("library.py", "def route(quick=False): pass")]
    rows = extract(preamble + "route(quick=True)", preamble + "route()", defs, "py")
    assert not any("default" in r for r in rows)


def test_python_relative_import_respects_the_test_module_location():
    source = "from .library import route\n"
    (fact,) = extract(
        source + "route(quick=True)",
        source + "route()",
        [
            ("/app/library.py", "def route(quick=False): pass"),
            ("/app/sub/library.py", "def route(quick=True): pass"),
        ],
        "py",
    )
    assert fact["default"]["path"] == "/app/library.py"


def test_js_imported_default_matches_a_unique_export_and_reuses_parse_tree():
    source = 'import {route as go} from "./route.js"; '
    args = (
        source + "go({quick:true})",
        source + "go({})",
        [
            ("/app/another.ts", "export function route({quick=true}) {}"),
            ("/app/route.ts", "export function route({quick=false}) {}"),
        ],
    )
    (fact,) = extract(*args)
    assert fact["default"]["path"] == "/app/route.ts"


@pytest.mark.parametrize(
    "intro",
    [
        'import {route} from "other";',
        'import {route} from "./route"; import {route} from "./elsewhere";',
        'import type {route} from "./route";',
        "",
    ],
)
def test_unknown_js_origin_never_uses_an_unrelated_sole_definition(intro):
    rows = extract(
        intro + "route({quick:true})",
        intro + "route({})",
        [
            ("/app/route.ts", "export function route({quick=false}) {}"),
        ],
    )
    assert not any("default" in row for row in rows)


@pytest.mark.parametrize(
    "extra",
    [
        "options.x = true;",
        "delete options.x;",
        "Object.assign(options, source);",
        "const alias = options; alias.x = true;",
        "arguments[0].x = true;",
        "consume(options);",
    ],
)
def test_forwarded_argument_must_be_unmodified_in_both_calls(extra):
    base = 'import {route} from "./service"; function wrapper(options) { %s return route(options); } '
    defs = [("/app/service.ts", "export function route({x=false}) {}")]
    yes = base % "" + "wrapper({x:true})"
    no = base % "" + "wrapper({})"
    (fact,) = extract(yes, no, defs)
    assert fact["default"]["value"] == "false"
    for first, second in [
        (base % extra + "wrapper({x:true})", no),
        (yes, base % extra + "wrapper({})"),
        (base % extra + "wrapper({x:true})", base % extra + "wrapper({})"),
    ]:
        rows = extract(first, second, defs)
        assert not any("default" in r for r in rows)


def test_forwarded_call_needs_the_same_other_operands_and_module():
    def wrapper(module, context, opts):
        return f"""import {{route}} from "./{module}.js";
            function run(opts) {{ return route({context}, opts) }}
            run({opts})
        """

    impl = "export function route(ctx,{quick=true}) {}"
    defs = [("/app/lib.ts", impl), ("/app/alt.ts", impl)]
    first = wrapper("lib", 1, "{quick:false}")
    (fact,) = extract(first, wrapper("lib", 1, "{}"), defs)
    assert fact["default"]["path"] == "/app/lib.ts"
    for second in (wrapper("lib", 2, "{}"), wrapper("alt", 1, "{}")):
        assert not any("default" in row for row in extract(first, second, defs))


@pytest.mark.parametrize(
    "declaration",
    [
        "function route({quick=false}){}",
        "export default function route({quick=false}){}",
        "export function route({quick=false}){} export function route({quick=true}){}",
    ],
)
def test_js_requires_unique_named_export(declaration):
    prelude = 'import {route} from "./api.js"; '
    (fact,) = extract(
        prelude + "route({quick:true})",
        prelude + "route({})",
        [("/app/api.ts", declaration)],
    )
    assert "default" not in fact


def test_named_argument_does_not_bind_a_positional_only_formal():
    prelude = "from library import route\n"
    (row,) = extract(
        prelude + "route(quick=True)",
        prelude + "route()",
        [
            ("library.py", "def route(quick=False, /, **kwargs): pass"),
        ],
        "py",
    )
    assert "default" not in row


@pytest.mark.parametrize(
    "replacement",
    [
        "route = other",
        "from other import route",
        "if condition: route = other",
        "from other import *",
    ],
)
def test_rebinding_in_the_definition_module_cannot_supply_a_python_default(replacement):
    intro = "from library import route\n"
    (row,) = extract(
        intro + "route(quick=True)",
        intro + "route()",
        [
            ("library.py", "def route(quick=False): pass\n" + replacement),
        ],
        "py",
    )
    assert "default" not in row


@pytest.mark.parametrize("replaced", ["source", "wrapper"])
def test_rebinding_the_js_consumer_removes_declaration_support(replaced):
    intro = 'import {route} from "./api.js"; function wrapper(options){return route(options)}; '
    source = "export function route({quick=false}) {}"
    if replaced == "source":
        source += "route = other;"
    else:
        intro += "wrapper = other;"
    (fact,) = extract(
        intro + "wrapper({quick:true})",
        intro + "wrapper({})",
        [("/app/api.ts", source)],
    )
    assert "default" not in fact
