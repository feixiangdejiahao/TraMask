"""Transfer a witnessed inner operand and keep the observation at return."""

import pytest

from tests.path_fixtures import proposals as project

CALL = 'const a = inspect("outer(fast mark raw)", {format: 1}); '
HOST = CALL + "print(a.entry.type);"
PAIR = """
inspect("inner(fast mark alt)", {format: 2});
inspect("inner(mark alt)", {format: 2});
"""
OBSERVER = """
const b = inspect("extra(fast mark blue)", {});
print(b.entry.type, b.entry.nodes[0].name);
"""


def test_transfer_same_payload_to_both_rows_and_rebind_deeper_read():
    (row,) = project(HOST, PAIR, OBSERVER)
    assert (row["host"], row["donor"], row["support"]) == ("U1", "X1", "X2")
    assert "{format: 1}" in row["keep"]
    assert "outer(fast mark alt)" in row["control"]
    assert "outer(mark alt)" in row["variant"]
    assert "a.entry.type" in row["read"]
    assert "a.entry.nodes[0].name" in row["read"]
    assert "b.entry" not in row["read"]


def test_another_read_must_extend_the_same_calls_existing_observations():
    for other in (
        OBSERVER.replace("b.entry.type, ", ""),
        OBSERVER.replace("inspect", "other"),
    ):
        (row,) = project(HOST, PAIR, other)
        assert "support" not in row
        assert "a.entry.type" in row["read"]
        assert "nodes" not in row["read"]


def test_require_matched_alternatives_and_unseen_whole_call():
    assert not project(HOST, 'inspect("inner(mark alt)", {format: 2});')
    assert not project(HOST, PAIR.replace("fast mark alt", "fast mark blue"))
    assert not project(HOST, PAIR.replace("format: 2", "format: 3", 1))
    prior = 'inspect("outer( mark alt )", {format: 1});'
    assert project(HOST, PAIR, prior)
    assert not project(HOST, PAIR, "const b = " + prior + " print(b.entry.type);")


@pytest.mark.parametrize(
    "actions",
    [
        "a.out = 1; print(a.out);",
        "a.rows[0].field = 2; print(a.rows[0].field);",
        "a.out += 2; print(a.out);",
        "a.fit(); print(a.out);",
        "a.rows[0].fit(); print(a.rows[0].field);",
        "const b = other(); print(b.out);",
    ],
)
def test_writes_methods_and_other_receivers_are_not_initial_reads(actions):
    assert not project(CALL + actions, PAIR)


def test_keep_actual_comparison_before_a_mutating_call():
    (row,) = project(CALL + "if (a.ok === true) a.fit(); print(a.out);", PAIR)
    assert "a.ok" in row["read"]
    assert "a.fit" not in row["read"] and "a.out" not in row["read"]
