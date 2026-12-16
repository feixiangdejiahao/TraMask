"""Validate inheritance contrasts against real call-site and field extraction."""

import pytest

from tests.path_fixtures import proposals


def test_field_owned_by_nested_dictionary_at_same_consumer():
    host = 'print(resolve({"limit": 5, "name": "sync"}))'
    donor = 'result = resolve({"limit": 9, "job": {"limit": 9, "name": "work"}})\nprint(result)'
    (row,) = proposals(host, donor, suffix="py")
    assert row["host"] == "U1" and row["donor"] == "X1"
    assert '"limit": 9' in row["keep"]
    assert '"limit": 5' in row["control"] and '"limit": 5' in row["variant"]
    assert "resolve" in row["read"]


def test_jsx_table_preserves_the_row_with_equal_settings():
    host = 'const r = inspect(<Scope quota={2} ratio="a b">β</Scope>, 11); observe(r)'
    donor = """const cases = [
        [<Scope quota={6}><Scope quota={7} ratio="a">a</Scope></Scope>, 99],
        [<Scope quota={8}><Scope quota={8} ratio="c">b</Scope></Scope>, 10]
    ];
    for (const [context, n] of cases) {
        const value = inspect(context, n)
        observe(value)
    }"""
    (row,) = proposals(host, donor, suffix="tsx")
    assert "quota={8} at L3" in row["keep"]
    assert "at L6" in row["keep"]
    assert "quota={2}" in row["variant"]
    assert "inspect" in row["read"]


@pytest.mark.parametrize(
    "host",
    [
        'resolve({limit: 5, other: "x"})',
        'resolve({limit: 9, name: "sync"})',
        'other({limit: 5, name: "sync"})',
        'resolve(false, {limit: 5, name: "sync"})',
        'resolve({limit: 5, name: "sync", limit:y})',
        'resolve({limit: 5, name: "sync", [key]:y})',
        'resolve({limit: 5, name: "sync", ...rest})',
    ],
)
def test_require_independent_role_value_and_unique_static_members(host):
    donor = 'observe(resolve({limit: 9, job: {limit: 9, name: "sync"}}))'
    assert proposals(f"observe({host})", donor) == []


@pytest.mark.parametrize(
    "donor",
    [
        '{limit: 9, job: {limit: 3, name: "sync"}}',
        '{a: {limit: 9}, b: {limit: 9, name: "sync"}}',
        '{limit: 9, job: {...base, limit: 9, name: "sync"}}',
        '{limit: 9, job: {limit: 9, name: "sync", limit:y}}',
        '{limit: 9, job: {limit: 9, name: "sync", [name]:y}}',
        '{limit: 9, job: {limit: 9, name: "sync"}, limit:y}',
        '{limit: 9, job: {limit: 9, name: "sync"}, "limit":y}',
    ],
)
def test_no_equality_witness_when_siblings_differ_or_fields_can_be_overridden(donor):
    host = 'observe(resolve({limit: 5, name: "sync"}))'
    assert proposals(host, f"observe(resolve({donor}))") == []


def test_repeated_nested_values_same_line_have_distinct_positions():
    standalone = "observe(resolve({limit: 5, id: 6}))"
    item = "{limit: 9, id: 1}"
    source = f'observe(resolve({{label:"β", limit:9, a:{item}, b:{item}}}))'
    rows = proposals(standalone, source)
    assert len(rows) == 2
    for find in (bytes.index, bytes.rindex):
        position = find(source.encode(), item.encode()) + 1
        assert sum(f"L1 byte column {position} " in r["control"] for r in rows) == 1


def test_comments_do_not_supply_payload():
    assert (
        proposals(
            "observe(resolve({limit: 5, /* note */}))",
            "observe(resolve({limit: 9, job: {limit: 9, /* note */}}))",
        )
        == []
    )


def test_mismatched_component_roles():
    donor = "observe(inspect(<Panel x={2}><Label x={2}><Icon/></Label></Panel>))"
    for payload in ("<Label x={4}><Glyph/></Label>", "<Tag x={4}><Icon/></Tag>"):
        assert proposals(f"observe(inspect({payload}))", donor, suffix="tsx") == []
