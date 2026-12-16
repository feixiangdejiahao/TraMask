"""A joint read must stay on the same object across the observed interval."""

import pytest

from tests.path_fixtures import proposals

HOST = """function run() {
    const title = "é";
    const db = connect();
    const one = db.query(filter(red));
    const two = db.query(filter(saved(blue)));
    log(one, two);
    db.activate(item);
    db.commit(item, at(now()));
    expect(db.query(filter(saved(blue)))).toContain(item);
    expect(db.query(filter(red))).toContain(item);
}"""


def joint(host, *others):
    return proposals(
        host,
        *("const other = connect(); " + text for text in others),
        issue="Query matching elements",
    )


def test_whole_interval_and_binary_positions_with_reversed_second_reads():
    (row,) = joint(
        HOST,
        "other.query(filter(red), {limit: 2});",
        "other.query(filter(saved(blue)), red);",
    )
    assert (row["host"], row["donor"]) == ("U1", "X2")
    assert "db.activate(item)\ndb.commit(item, at(now()))" in row["keep"]
    assert not any(s in row["keep"] for s in ("expect", "log("))
    offsets = [event["span"][0] for event in row["path"]["window"]]
    assert offsets == sorted(offsets)
    combined = "db.query(filter(saved(blue)), filter(red))"
    assert combined in row["variant"] and row["path"]["edit"]["after"] == combined
    assert "before each group" in row["variant"]
    assert "joint result" in row["read"]
    assert "before and immediately after" in row["read"]
    assert "toContain" not in row["read"]


def test_preserve_the_first_operand_across_local_names():
    (row,) = joint(
        HOST,
        "const arg = filter(saved(blue)); const tag = item({value: 1}); other.query(arg, tag);",
    )
    assert "db.query(filter(saved(blue)), filter(red))" in row["variant"]
    (row,) = joint(HOST, "other.query(filter(red), beta);")
    assert "db.query(filter(red), filter(saved(blue)))" in row["variant"]


@pytest.mark.parametrize(
    "donor",
    [
        "other.query(filter(red), {limit: 1})",
        "const opts = {limit: 1}; other.query(filter(red), opts)",
        "other.query(filter(red), false)",
        "const limit = 2; other.query(filter(red), limit)",
        "const n = 2; const limit = n; other.query(filter(red), limit)",
        "other.query(filter(red), true)",
        "other.query(filter(red), null)",
        "other.query(filter(red), options())",
        "other.query(filter(red), ...rest)",
        "other.query('filter(red)', beta)",
        "other.query(left, right)",
        "other.query(filter(unrelated), beta)",
        "const alt = different(); alt.query(filter(red), beta)",
    ],
)
def test_other_argument_roles_and_unmatched_inputs_are_not_binary_evidence(donor):
    assert joint(HOST, donor) == []


def test_existing_joint_or_nonpersistent_receiver_is_not_a_new_shared_read():
    donor = "other.query(filter(red), beta)"
    known = HOST.replace("log(one, two);", "db.query(filter(red),filter(saved(blue)));")
    assert joint(known, donor) == []
    aliased = HOST.replace(
        "log(one, two);",
        "const a = filter(red); const b = filter(saved(blue)); db.query(a,b);",
    )
    assert joint(aliased, donor) == []
    assert joint(HOST.replace("db.query", "open().query"), donor) == []
    assert joint(HOST.replace("const db = connect();", ""), donor) == []
    unrelated = HOST.replace("db.activate", "item.activate").replace(
        "db.commit", "item.commit"
    )
    assert joint(unrelated, donor) == []


def test_python_keyword_is_not_a_second_positional_operand():
    host = """db = connect()
db.query(tag(a))
db.query(tag(b))
db.update()
print(db.query(tag(a)))
print(db.query(tag(b)))
"""
    donor = "db = connect()\ndb.query(tag(a), b)"
    opts = {"suffix": "py", "issue": "Query matching elements"}
    (row,) = proposals(host, donor, **opts)
    assert "query(tag(a), tag(b))" in row["variant"]
    assert proposals(host.replace("query(tag", "query(key=tag"), donor, **opts) == []
    for value in ("key=b", "False", "True", "None"):
        assert proposals(host, donor.replace(", b)", f", {value})"), **opts) == []
    assert proposals(host.replace("db.update()", "# no event"), donor, **opts) == []


def test_shared_query_preserves_saved_identity_and_each_observation_order():
    host = """world = createWorld()
x = added(a)
y = added(b)
world.query(x)
world.query(y)
world.update()
print(world.query(y))
print(world.query(x))
"""
    (row,) = proposals(
        host,
        "w = createWorld()\nw.query(added(a), other)",
        suffix="py",
        issue="query added",
    )
    assert "world.query(x) then world.query(y)" in row["control"]
    assert "world.query(y) then world.query(x)" in row["control"]
    assert [e["call"] for e in row["path"]["window"]] == [3, 4, 5, 7, 9]

    class World:
        def query(self, *objects):
            return objects

    x, y = object(), object()
    actual = eval(row["path"]["edit"]["after"], dict(world=World(), x=x, y=y))
    assert actual == (x, y)


def test_joint_insertion_cannot_move_a_later_factory_before_the_first_read():
    host = """world = createWorld()
x = added(a)
world.query(x)
y = added(b)
world.query(y)
world.update()
print(world.query(y))
print(world.query(x))
"""
    assert not proposals(
        host,
        "w = createWorld()\nw.query(added(a), other)",
        suffix="py",
        issue="query added",
    )
