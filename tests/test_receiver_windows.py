"""A configuration setting can reach a read through several uses of one receiver."""

import pytest

from tests.path_fixtures import proposals

HOST = """
const c = make({options: {policy: 'one', depth: 4}});
c.retain('id');
const saved = c;
const item = create(5);
const out = saved.convert(c.prepare(item));
print(out.data.child);
"""
DONOR = """
const d = make({options: {policy: 'all'}});
const result = d.convert(d.prepare(value));
print(result.data);
"""


def edits(host=HOST, donor=DONOR):
    return [
        r
        for r in proposals(host, donor, issue="policy setting")
        if r["path"]["slot"] == "policy"
    ]


def test_carry_one_setting_across_actions_and_reconverging_uses():
    (row,) = edits()
    assert [s["api"] for s in row["path"]["window"]] == ["retain", "prepare", "convert"]
    assert "policy: 'all', depth: 4" in row["variant"]
    assert "out.data.child" in row["read"]
    assert "c.retain('id')" in row["keep"]


@pytest.mark.parametrize(
    "action",
    [
        "saved.policy = 'all';",
        "saved[flag] = false;",
        "use(saved);",
        "if (flag) saved.prepare(item);",
        "saved.counter++;",
    ],
)
def test_write_or_escape_of_any_live_alias_ends_the_window(action):
    assert not edits(HOST.replace("const out", action + "const out"))


def test_only_same_input_and_observation_paths_are_interchangeable():
    assert not edits(donor=DONOR.replace("options", "alternate"))
    assert not edits(donor=DONOR.replace("result.data", "result.stats"))
    assert not edits(donor=DONOR.replace("policy: 'all'", "policy: 'all', depth: 1"))
    assert not edits(host=HOST.replace("saved.convert", "other.convert"))


def test_renamed_object_and_extracted_intermediate_still_cover_the_window():
    equivalent = (
        HOST.replace("'one'", "'all'")
        .replace("saved", "alias")
        .replace(
            "const out = alias.convert(c.prepare(item))",
            "const v = c.prepare(item); const out = alias.convert(v)",
        )
    )
    assert not edits(donor=equivalent)
    assert edits(donor=equivalent.replace("create(5)", "create(6)"))


def test_keyword_operand_can_cross_a_state_action():
    host = "c=client(style='flat')\nc.configure(3)\nr=c.run(x)\nprint(r.details)"
    donor = "d=client(style='tree')\nr=d.run(y)\nprint(r.details)"
    (row,) = proposals(host, donor, issue="style", suffix="py")
    assert [s["api"] for s in row["path"]["window"]] == ["configure", "run"]
    assert "style='tree'" in row["variant"]


def test_only_matching_observations_cover_the_changed_configuration():
    def policy_change(prior_read):
        prior = (
            HOST.replace("'one'", "'all'")
            .replace("out.data.child", prior_read)
            .replace("out.", "result.")
            .replace("const out ", "const result ")
        )
        return [
            row
            for row in proposals(HOST, DONOR, prior, issue="policy setting")
            if row["path"]["slot"] == "policy"
        ]

    assert policy_change("out.stats")
    assert policy_change("out.data")
    assert not policy_change("out.data.child")
    assert not policy_change("out.data.child, out.stats")
