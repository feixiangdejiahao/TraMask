"""Only transfer an observed value change when the host still lacks it."""

from tests.path_fixtures import proposals


def project(host, *clients, issue="Report invalid input to convert"):
    return proposals(host, *clients, suffix="py", issue=issue)


HOST = 'r = convert({"inner": {"count": 1, "label": "α"}}, Outer)\nprint(r.value)'
BASE = 'convert({"child": {"count": 1}}, Parent)'
CHANGE = 'convert({"child": {"count": "bad"}}, Parent)'
TRANSFER = 'convert({"inner": {"count": "bad", "label": "α"}}, Outer)'


def test_witness_bridges_equal_values_across_two_call_contexts():
    (row,) = project(HOST, BASE, CHANGE)
    assert (row["host"], row["support"], row["donor"]) == ("U1", "X1", "X2")
    assert 'convert({"inner": {"count": 1, "label": "α"}}, Outer)' in row["control"]
    assert TRANSFER in row["variant"]
    assert "r.value" in row["read"]


def test_missing_shared_value_or_already_exercised_transfer():
    assert not project(HOST, CHANGE)
    assert not project(HOST, BASE.replace("1", "2"), CHANGE)
    # Seeing the input alone cannot establish that its result was checked.
    assert project(HOST, BASE, CHANGE, TRANSFER)
    observed = "out = " + TRANSFER + "\nprint(out.value)"
    assert not project(HOST, BASE, CHANGE, observed)
    # Same outer type, but the field lives on a different inner record.
    assert project(HOST, BASE, CHANGE, CHANGE.replace("Parent", "Outer"))
    assert not project(HOST, BASE, CHANGE, issue="Update licensing documentation")


def test_same_named_parameters_belong_to_their_own_calls():
    (direct,) = project(
        "r = convert(count=1, mode=Outer)\nprint(r.value)",
        "convert(count=1, mode=Parent)",
        "convert(count=2, mode=Parent)",
    )
    assert "convert(count=2, mode=Outer)" in direct["variant"]
    assert not project(
        "r = convert(build(count=1), Outer)\nprint(r.value)",
        "convert(plugin(count=1), Parent)",
        "convert(plugin(count=2), Parent)",
    )


def test_local_receiver_rename_is_not_an_independent_context():
    assert not project(
        "r = left.convert(count=1)\nprint(r.value)",
        "right.convert(count=1)",
        "right.convert(count=2)",
    )


def test_no_transfer_if_the_record_may_overwrite_the_selected_value():
    for extra in ('"count": 2', "**other"):
        assert not project(
            HOST.replace('1, "label"', f'1, {extra}, "label"'), BASE, CHANGE
        )
