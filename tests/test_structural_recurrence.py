"""The recovered evidence describes object relations, not a type vocabulary."""

from copy import deepcopy

import pytest

from eviweave.structural_recurrence import infer, transplant


def box(body):
    return {"go": "#/bank/a~1b", "bank": {"a/b": body}}


BACK = {"go": "#/bank/a~1b"}
HOST = box({"channels": {"cargo": {"payload": {**BACK, "label": 7}}}})
ARM = {"mode": 1, "via": {"next": BACK}}
END = {"mode": 2, "units": 1}
OTHER = box({"paths": [END, ARM]})
ROWS = [{"id": 7}, {"cargo": [{"id": 8}, {"id": 9}]}]
READS = [0, {}, {"next": {"next": 0}}]


def test_substitution_keeps_annotation_terminal_and_original_paths():
    original = deepcopy((HOST, OTHER, ROWS, READS))
    host = infer(HOST, ROWS)
    donor = infer(OTHER, READS)
    change = transplant(HOST, host, donor)
    assert change["site"] == ("bank", "a/b", "channels", "cargo", "payload")
    assert change["after"] == {"paths": [END, {**BACK, "label": 7}]}
    assert change["input"]["path"] == ("cargo", 0)
    assert change["from_input"]["path"] == ("next", "next")
    assert change["from_input"]["terminal"] == 0
    assert change["from_input"]["stop"] == 0
    assert original == (HOST, OTHER, ROWS, READS)


def test_repeated_projection_without_root_terminal_retains_its_real_location():
    nested = infer(box({"fork": [ARM, END]}), READS[1:])
    assert nested["sample"]["read"] == 1
    assert nested["sample"]["stop"] is None
    assert nested["choice"]["arm"] == 0
    assert nested["choice"]["tags"] == ["mode"]


def test_different_definitions_and_nested_reads_need_no_shared_data_names():
    alternate = {
        "go": "#/nodes/leaf",
        "nodes": {
            "leaf": {
                "cases": [
                    {"flag": False, "inside": {"a": {"b": {"go": "#/nodes/leaf"}}}},
                    {"flag": True},
                ]
            }
        },
    }
    donor = infer(alternate, [None, {"a": {"b": None}}])
    proposal = transplant(HOST, infer(HOST, ROWS), donor)
    assert proposal["after"]["cases"][0] == {**BACK, "label": 7}
    assert proposal["from_input"]["terminal"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"next": {"go": "#/bank/missing"}},
        {"next": {"jump": "#/bank/a~1b"}},
        {"next": BACK, "also": BACK},
        {"next": {"go": "#/bank/a~1b"}, "unused": "#/else"},
        {"paths": [END, END]},
        {"paths": [ARM, ARM]},
        {"paths": [ARM, END, {"mode": 3}]},
        {"paths": [ARM, {"mode": 1}]},
        {"paths": [ARM, {"other": 1}]},
        {"paths": [ARM, {"mode": 2, "go": "#/other"}]},
        {"paths": [ARM, END], "another": []},
    ],
)
def test_no_unambiguous_alternative(body):
    assert infer(box(body), READS) is None


@pytest.mark.parametrize(
    "reads",
    [
        [0, {"unknown": {"next": 0}}],
        [0, {"next": False}],
        [1, {"next": 0}],
        [0, {"next": []}],
        [{"next": {"next": 0}}],
        [None, {}],
    ],
)
def test_no_terminal_witness(reads):
    assert infer(OTHER, reads) is None


def test_no_projection_on_wrong_field_or_ambiguous_projection():
    assert infer(HOST, [{"cargo": [{}]}]) is None
    assert infer(HOST, [{}, {"box": [{}]}]) is None
    assert infer(HOST, [{}, {"cargo": [3]}]) is None
    assert infer(HOST, [{}, {"cargo": [{"payload": {}}]}]) is None


def test_unresolved_or_multiple_entry_links_and_incompatible_key():
    assert infer({**HOST, "go": "#/bank/bad~9"}, ROWS) is None
    assert infer({**HOST, "more": "#/bank/a~1b"}, ROWS) is None
    document = {"begin": "#/t", "t": {"cargo": {"begin": "#/t"}}}
    different = infer(document, ROWS)
    donor = infer(OTHER, READS)
    assert transplant(document, different, donor) is None
    assert transplant(OTHER, donor, donor) is None


def test_a_sequence_can_have_the_same_shape_as_alternatives():
    # The successful match here deliberately records a limit of the inference.
    # Nothing in the object says whether both steps must run in order.
    sequence = box(
        {
            "steps": [
                {"operation": "prepare"},
                {"operation": "forward", "next": BACK},
            ]
        }
    )
    candidate = infer(sequence, READS)
    assert candidate["choice"]["tags"] == ["operation"]
    assert candidate["sample"]["terminal"] == 0


def test_unnamed_vocabulary_reaches_a_real_nested_source_and_reader():
    from tests.test_value_routes import routes

    host = """import { bake } from 'recipe';
    const f = bake({go:'#/bank/J', bank:{J:{via:{children:{row:{go:'#/bank/J',memo:3}}}}}});
    print(f.scan({}),f.scan({children:[{}]}));"""
    donor = """import { bake } from 'recipe';
    const g = bake({go:'#/def/X', def:{X:{paths:[{mode:1,via:{more:{go:'#/def/X'}}},{mode:2}]}}});
    print(g.scan({}),g.scan({more:{more:0}}));"""
    (edit,) = routes(host, donor)
    assert "input.children[0]" in edit.read and "more:{more:0}" in edit.read
    assert edit.delta.before == "{go:'#/bank/J',memo:3}"
    assert edit.delta.after == '{"paths": [{"go": "#/bank/J", "memo": 3}, {"mode": 2}]}'
