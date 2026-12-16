"""Positional interventions inside literals use the real argument and result."""

import pytest

from tests.path_fixtures import proposals


def sequence_edits(host, *donors, suffix="tsx"):
    return [
        row
        for row in proposals(host, *donors, suffix=suffix, issue="paint mask transform")
        if "mask[" in row["path"]["slot"]
    ]


def render(value, contents="A"):
    return f'const out = paint(<Label mask="{value}"><I>{contents}</I></Label>); print(out);'


def test_preserve_compound_term_and_move_only_same_position():
    host = render("fold(inner(4, 2), 9)   3em")
    (row,) = sequence_edits(host, render("6 8"))
    assert row["path"]["slot"] == "arg0.Label.mask[1]"
    edit = row["path"]["edit"]
    assert edit["before"] == "3em" and edit["after"] == "8"
    assert "fold(inner(4, 2), 9)   8" in row["variant"]
    assert host.encode()[slice(*edit["span"])] == b"3em"
    assert "paint" in row["read"]


def test_alignment_requires_unchanged_children_and_an_unseen_joint_shape():
    host = render("fold(κ, 3) 4em")
    donor = render("4 8")
    assert sequence_edits(host, donor)
    assert not sequence_edits(host, render("4 8", "other"))
    assert not sequence_edits(host, render("4 8 0"))
    assert not sequence_edits(host, donor, render("fold(κ, 3) 8"))
    assert not sequence_edits(host.replace("print(out);", ""), donor)


@pytest.mark.parametrize(
    "value", ["(fold(1, 2) 3px", "1 * 2px", "1 2px (", "1 2px \\t"]
)
def test_unresolved_terms_are_not_positional_edits(value):
    assert not sequence_edits(render(value), render("4 8"))


def test_named_record_positions_use_the_whole_field_path_and_byte_span():
    def call(key, value):
        return "p = paint({'" + key + "': {'mask': '" + value + "'}})\nprint(p)"

    host = call("shape", "rotate(δ, 3) 2%")
    (row,) = sequence_edits(host, call("shape", "2 4"), suffix="py")
    assert row["path"]["slot"] == "arg0.shape.mask[1]"
    assert host.encode()[slice(*row["path"]["edit"]["span"])] == b"2%"
    assert not sequence_edits(host, call("another", "2 4"), suffix="py")
