"""A prior composition covers only the consumer inputs it actually used."""

import pytest

from tests.path_fixtures import proposals

HOST = """
const output = renderer("wide");
const plan = build(1);
const detail = true;
const view = output.render(plan, detail);
print(view.name);
"""


@pytest.mark.parametrize(
    "other",
    [
        'renderer("wide").render(build(2), false);',
        'renderer("wide").render(build(2));',
    ],
)
def test_other_consumer_settings_leave_a_missing_composition(other):
    (row,) = proposals(HOST, other, issue="build render")
    assert "build(2)" in row["variant"]
    assert "output.render(plan, detail)" in row["keep"]
    assert "view.name" in row["read"]


def test_different_receiver_and_argument_leave_two_independent_compositions():
    other = 'const output = renderer("small"); output.render(build(2), true);'
    rows = proposals(HOST, other, issue="build render")
    assert {r["path"]["at"]["api"]: r["path"]["edit"]["after"] for r in rows} == {
        "renderer": '"small"',
        "build": "2",
    }


def test_extracting_local_variables_does_not_create_a_new_composition():
    known = 'renderer("wide").render(build(2), true);'
    assert proposals(HOST, known, issue="build render")
    assert proposals(
        HOST, "const v = " + known + "print(v.other);", issue="build render"
    )
    assert not proposals(
        HOST, "const v = " + known + "print(v.name);", issue="build render"
    )


def test_receiver_alternative_may_already_cover_this_input_in_another_use():
    host = """codec = reader(cached=False)
text = "β"
entry = codec.decode(text)
print(entry.name)
"""
    donor = 'reader(cached=True).decode("Ω")'
    known = 'reader(cached=True).decode("β")'
    (row,) = proposals(host, donor, suffix="py", issue="decode")
    assert "reader(cached=True)" in row["variant"]
    assert proposals(host, donor, known, suffix="py", issue="decode")
    assert not proposals(
        host,
        donor,
        "result = " + known + "\nprint(result.name)",
        suffix="py",
        issue="decode",
    )


@pytest.mark.parametrize("argument", ["plan", "normalize(plan)"])
def test_consumer_cannot_hold_a_dependent_argument_fixed(argument):
    host = f"const plan = build(1); const v = render(plan, {argument}); print(v.name);"
    assert not proposals(host, "build(2);", issue="build render")


MULTI = """
const plan = build(1);
const compiled = load(plan);
const result = render(compiled, true);
print(result.length);
"""


def test_terminal_observation_requires_the_entire_input_path():
    (row,) = proposals(MULTI, "load(build(2));", issue="render")
    assert [c["api"] for c in row["path"]["window"]] == ["load", "render"]
    assert "load(plan)" in row["keep"] and "render(compiled, true)" in row["keep"]
    assert "build(2)" in row["variant"]
    assert "result.length" in row["read"]
    assert proposals(MULTI, "render(load(build(2)), true);", issue="render")
    assert not proposals(
        MULTI, "const v=render(load(build(2)), true);print(v.length);", issue="render"
    )
    assert proposals(MULTI, "render(load(build(2)), false);", issue="render")


def test_multistep_intervention_must_reach_only_one_input_at_every_step():
    assert not proposals(MULTI.replace("true", "plan"), "build(2);", issue="render")
    assert not proposals(
        MULTI.replace("true", "copy(plan)"), "build(2);", issue="render"
    )
    assert not proposals(
        MULTI.replace("const result", "compiled.change(); const result"),
        "build(2);",
        issue="render",
    )
