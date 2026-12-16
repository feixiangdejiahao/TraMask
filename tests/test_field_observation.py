"""Only a read of the affected record can witness its omitted field."""

import pytest

from tests.path_fixtures import proposals


def field_reads(checks):
    host = """const Tag = define({size: 1});
const scene = make();
scene.attach(Tag({size: 2}));
"""
    rows = proposals(
        host + checks, "define({size: 1, weight: 0});", issue="define size"
    )
    return [r["read"] for r in rows if r["path"]["slot"] == "field weight"]


@pytest.mark.parametrize(
    "check",
    [
        "expect(scene.lookup(Tag)).toBe(true);",
        "const result = scene.lookup(Tag); expect(result).toEqual(3);",
        "expect(scene.lookup(Tag)).toStrictEqual('ok');",
    ],
)
def test_scalar_result_cannot_expose_a_field(check):
    assert not field_reads(check)


def test_keep_record_after_separate_boolean_observation():
    (read,) = field_reads(
        "expect(scene.lookup(Tag)).toBe(false);"
        "expect(scene.load(Tag)).toEqual({size: 2});"
    )
    assert "scene.load(Tag)" in read
    assert "scene.lookup(Tag)" not in read


def test_boolean_field_does_not_make_returned_record_a_scalar():
    (read,) = field_reads("expect(scene.lookup(Tag).active).toBe(true);")
    assert "scene.lookup(Tag)" in read
