"""Recover an actual shared cell, two lifetimes and a one-option contrast."""

import hashlib

from eviweave.semantic_selection.context_order import order_links
from tests.path_fixtures import call_sites, proposals, rank_paths


def materials(other, observation="expect(meter.report).toBeTruthy();"):
    mod = """let state={}
export function setPlan(options) { state = options; }
export function acquire() { return state; }
"""
    src = {
        "path": "/p/api.ts",
        "sha256": hashlib.sha256(mod.encode()).hexdigest(),
        "text": mod,
    }
    prefix = "import {setPlan,acquire} from './api'; // octet Δ"
    programs = []
    for k, body in enumerate(
        (
            f"""
beforeEach(()=>{{ setPlan({other}); }});
test("read",()=>{{
 setPlan({{ unit: 2 }});
 const meter=acquire();
 meter.sample();
 {observation}
}});
""",
            """
test("two modes",()=>{
 const other=acquire();
 setPlan({});
 other.sample();
 setPlan({});
 other.sample();
});
""",
        )
    ):
        full = prefix + "\n // unused\n" + body
        digest = hashlib.sha256(full.encode()).hexdigest()
        programs.append(
            {
                "source": str(k),
                "id": digest,
                "sha256": digest,
                "path": f"/p/{k}.test.ts",
                "text": prefix + "\n" + body,
                "ranges": [
                    [0, len(prefix.encode())],
                    [len(full.encode()) - len(body.encode()), len(full.encode())],
                ],
                "parts": [],
            }
        )
    sites = call_sites(programs)
    links = order_links(
        programs, [{"a": 0, "b": 1}], {"src": src}, {src["path"]: src["sha256"]}
    )
    (receipt,) = links[0]
    host = receipt["host"]
    relation = {
        "atom": (
            "shared_state_wrapper_order",
            host["constructor"],
            host["transition"],
            host["receiver_action"],
            host["field"],
        ),
        "receipt": receipt,
        "target": host["transition"],
        "port": "invocation",
    }
    return programs, sites, [{"source_relations": [relation]}]


def projection(other, **kwargs):
    programs, sites, prior = materials(other, **kwargs)
    return rank_paths(
        programs, sites, prior=prior, issue="Expose the report under zoom."
    )


def test_setup_value_and_action_order_have_distinct_sources():
    row, reverse = projection("{ zoom: true, unit: 2 }")
    assert (row["a"], row["b"]) == (0, 1)
    assert row["path"]["edit"]["after"] != reverse["path"]["edit"]["after"]
    assert "acquire()" in row["keep"]
    assert "setPlan({ unit: 2 })" in row["control"]
    assert "setPlan({ zoom: true, unit: 2 })" in row["variant"]
    assert "meter.sample()" in row["read"] and "meter.report" in row["read"]
    assert "toBeTruthy" not in row["read"]
    assert row["path"]["slot"] == "zoom"


def test_no_difference_or_no_isolatable_lifetime_change():
    for other in (
        "{ unit: 2 }",
        "{ zoom: true, unit: 3 }",
        "{ ...defaults, unit: 2, zoom: true }",
    ):
        rows = projection(other)
        assert not rows


def test_method_read_keeps_the_observed_call_and_evaluates_it_once():
    for observation in (
        'expect(meter.report(1, "Δ")).toBeTruthy();',
        'const measured = meter.report(1, "Δ"); expect(measured).toBeTruthy();',
    ):
        row, reverse = projection("{ zoom: true, unit: 2 }", observation=observation)
        assert row["read"] == reverse["read"]
        assert row["read"].count('meter.report(1, "Δ")') == 1
        assert "exactly once" in row["read"] and "saved result" in row["read"]
        assert "typeof meter.report" not in row["read"]
        assert "toBeTruthy" not in row["read"]


def test_missing_call_or_argument_fragment_is_not_a_field_observation():
    programs, sites, prior = materials(
        "{ zoom: true, unit: 2 }", "expect(meter.report(\n1)).toBeTruthy();"
    )
    calls = sites[0]["sites"]
    sites[0]["sites"] = [call for call in calls if call["api"] != "report"]
    assert not rank_paths(programs, sites, prior=prior)

    sites[0]["sites"] = calls
    host = programs[0]
    lo, hi = host["ranges"][-1]
    cut = hi - len(host["text"].encode().split(b"report(")[-1])
    host["ranges"][-1:] = [[lo, cut], [cut + 1, hi]]
    assert not rank_paths(programs, sites, prior=prior)


def test_both_schedules_reach_first_use_with_the_same_last_configuration():
    row, reverse = projection("{ zoom: true, unit: 2 }")
    writes = {"setPlan({ zoom: true, unit: 2 })", "setPlan({ unit: 2 })"}
    final = set()
    for direction in (row, reverse):
        edit = direction["path"]["edit"]
        first, last, create = edit["before"].split(", then ")
        assert {first, last} == writes
        assert create == "acquire()"
        assert edit["after"] == f"{first}, then {create}, then {last}"
        final.add(last)
    assert final == writes


def test_order_preserves_the_consumed_projection():
    for expression in (
        "meter.report().status",
        "meter.report.status",
        "meter.reported[2]",
        "meter.report()?.status",
        "(meter.report()).status",
    ):
        row, reverse = projection(
            "{ zoom: true, unit: 2 }", observation=f"expect({expression}).toBeTruthy();"
        )
        assert (
            row["path"]["edit"]["observer"]
            == reverse["path"]["edit"]["observer"]
            == expression
        )
    for expression in ("meter.report().next()", "meter.report[consume()]"):
        assert not projection(
            "{ zoom: true, unit: 2 }", observation=f"expect({expression}).toBeTruthy();"
        )


API = b"""
let state={}, unrelated={};
export function apply(opts) { state=opts }
function current() { return state }
export function open() { return current() }
"""
CLIENT = """import {apply, open} from './api';
test('use',()=>{apply({width:3, active:true});const x=open();x.begin();expect(x.report).toBeTruthy();});"""
VALUE = """import {apply as configure} from './api';
test('settings',()=>{configure({width:3,active:false});});"""


def orders(*clients, api=API):
    rows = proposals(CLIENT, *clients, sources=[("/app/api.ts", api)])
    return [row for row in rows if row["path"]["source_proof"]]


def test_transitive_source_proof_can_supply_an_unobserved_order_and_transfer_an_aliased_option():
    rows = orders(VALUE)
    assert len(rows) == 2
    for row in rows:
        proof = row["path"]["source_proof"]
        assert proof[0] == "module_state_dependency"
        assert proof[-1][0]["cell"] == ("/app/api.ts", "state")
        assert proof[-1][0]["reads"][0]["calls"]
        assert "apply({width:3,active:false})" in row["variant"]
        assert "configure(" not in row["variant"]
        assert "x.begin()" in row["read"] and "x.report" in row["read"]


def test_alias_import_different_cells_or_shadowing_cannot_supply_a_dependency():
    assert not orders(VALUE.replace("./api", "./other"))
    assert not orders(VALUE.replace("()=>", "(configure)=>"))
    assert not orders(VALUE, api=API.replace(b"return state", b"return unrelated"))
    assert not orders(VALUE.replace("width:3", "width:4"))


def test_named_client_order_with_a_third_fragment_without_source_or_prior():
    schedule = """import {apply, open} from './api';
test('two',()=>{const y=open();apply({});y.begin();apply({});y.begin()})"""
    rows = proposals(CLIENT, VALUE, schedule)
    rows = [r for r in rows if r["path"]["source_proof"]]
    assert len(rows) == 2
    assert all(
        r["path"]["source_proof"][0] == "client_receiver_order"
        and r["support"] == "X1"
        and r["donor"] == "X2"
        for r in rows
    )
    assert not any(
        r["path"]["source_proof"]
        for r in proposals(
            CLIENT,
            VALUE,
            schedule.replace("const y=open()", "const y=open();const z=open()").replace(
                "y.begin()})", "z.begin()})"
            ),
        )
    )


def test_already_recorded_direction_is_not_a_gap():
    existing = """import {apply, open} from './api';
test('already',()=>{apply({width:3, active:true});const y=open();apply({width:3,active:false});y.begin();expect(y.report).toBeTruthy();});"""
    (row,) = orders(VALUE, existing)
    assert row["path"]["edit"]["after"].endswith("apply({width:3, active:true})")


def test_log_supplies_a_read_and_also_excludes_a_complete_recorded_schedule():
    client = CLIENT.replace(
        "expect(x.report).toBeTruthy()", "console.log(JSON.stringify(x.report()))"
    )
    existing = """import {apply, open} from './api';
test('already',()=>{apply({width:3, active:true});const y=open();apply({width:3,active:false});y.begin();console.log(y.report());});"""

    def selected(*clients):
        return [
            row
            for row in proposals(*clients, sources=[("/app/api.ts", API)])
            if row["path"]["source_proof"]
        ]

    assert len(selected(client, VALUE)) == 2
    (row,) = selected(client, VALUE, existing)
    assert row["path"]["edit"]["observer"] == "x.report()"
    assert row["path"]["edit"]["after"].endswith("apply({width:3, active:true})")
    assert not selected(client.replace("()=>{", "(console)=>{"), VALUE)
