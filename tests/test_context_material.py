import pytest
from test_eviweave_context_pair_selection import experiment

from eviweave.context_material import project
from eviweave.operation_contexts import locate_contexts, operation_sites
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import rank_uniform_materials
from eviweave.validation_use import candidate_rows


def example(extra_read=""):
    programs, projection, pairs = experiment(
        [
            "k = '测试'\nv = target()\nprint(v.label)\n" + extra_read,
            "q = target({'count': 5})\nprint(q.size)\nr = target()\ncheck(r.label)\n",
        ]
    )
    sites = {p["id"]: operation_sites(program_profile(p)) for p in programs}
    ranked = rank_uniform_materials(
        programs,
        [0],
        pairs,
        projection,
        relation_unit="context_pair",
        record_contexts=True,
        budget=1,
    )
    (relation,) = candidate_rows(programs, ranked["choices"], ranked["evidence"])
    data = locate_contexts(relation, sites)
    pick = {"A": programs[0]["id"], "B": programs[1]["id"]}
    pair = {
        **pick,
        "undirected": [{"operation": "target", "varies": ["arg0", "result"]}],
    }
    doc = {
        "A": programs[0],
        "B": programs[1],
        "issue": "Support target count.",
        "code_connections": [],
    }
    return (
        [(1, doc, pick, [], [])],
        {"pairs": {"1": pair}, "programs": sites},
        {"1": data},
    )


def test_directed_repeated_calls_keep_actual_arguments_and_live_read_sites():
    records, archive, directed = example()
    text = project(records, archive, directed)[1]
    assert "Host P1.A L2 target() may feed print(v.label)" in text
    assert "donor P1.B L1 target({'count': 5}) may feed print(q.size)" in text
    assert "arg0,result" in text
    assert "also present P1.B L3 target()" in text


def test_another_consumer_of_the_same_result_survives_nested_field_reads():
    records, archive, directed = example("check(v.size)\n")
    text = project(records, archive, directed, distinct_reads=True)[1]
    assert "print(v.label) | also reads check(v.size)" in text
    assert "also reads v.label" not in text


def test_trace_and_argument_hints_preserve_spaces_in_source_literals():
    from eviweave.context_material import _reuse_locations, _trace_locations

    programs, _, _ = experiment(
        [
            "v = target('A              B   ')\nprint(v)\n",
            "v = target(\n    'A B')\nprint(v)\n",
        ]
    )
    pair = {"rank": 1, "A": programs[0], "B": programs[1]}
    sites = {s: operation_sites(program_profile(pair[s]))["sites"] for s in "AB"}
    trace = list(_trace_locations(1, pair, sites))
    hints = list(_reuse_locations(pair, {"common": ["target"]}, sites, "target"))
    for lines in (trace, hints):
        assert any("target('A              B   ')" in row for row in lines)
        assert any(r"target(\n    'A B')" in row for row in lines)


def test_archive_without_a_directed_witness_never_claims_transfer_direction():
    records, archive, _ = example()
    text = project(records, archive, {})[1]
    assert "Undirected hint" in text
    assert "P1.A L2" in text and "P1.B L3" in text
    assert "donor" not in text


def test_scope_limit_blocks_all_enrichment_even_when_full_sources_are_available():
    records, archive, directed = example()
    records[0][1]["input_scope"] = "excerpt"
    assert project(records, archive, directed) == {}


def test_incompatible_archive_orientation_is_an_error():
    records, archive, directed = example()
    p = archive["pairs"]["1"]
    p["A"], p["B"] = p["B"], p["A"]
    with pytest.raises(ValueError, match="P1"):
        project(records, archive, directed)


def test_current_match_must_bind_to_the_selected_orientation():
    from eviweave.context_material import grounded_evidence

    pick = {"rank": 1, "complete_identity": "x", "A": "a", "B": "b"}
    packages = {"x": [{"id": "a"}, {"id": "b"}]}
    matches = {"x": [{"origin": "spelling_contrast", "relation": {"A": "b", "B": "a"}}]}
    with pytest.raises(ValueError, match="P1"):
        grounded_evidence("Keep spelling", [pick], packages, matches)


def test_scope_limit_prevents_opening_an_unrestricted_search(tmp_path):
    from eviweave.artifacts import write_json
    from experiments.behavioral_masking.construct_cross_20261213.inputs import (
        combination_inputs,
    )

    write_json(tmp_path / "sample.json", {"text": ""})
    records, _, _ = example()
    pair = dict(records[0][1], rank=1, input_scope="reviewed excerpts only")
    evidence = combination_inputs("sample", "", [pair], tmp_path, tmp_path / "absent")
    assert evidence["pairs"][0]["A"] == pair["A"]
    assert not evidence["changes"] and not evidence["relations"]


def test_operation_index_keeps_alternate_consumers_and_collapses_pair_aliases():
    from eviweave.context_material import operation_groups, render_operations

    records, archive, _ = example("check(v.size)\n")
    groups = operation_groups(records, archive)
    assert groups == operation_groups(records + records, archive)
    text = render_operations(groups, "target")
    assert "P1.A L2 target() ~>" in text and "check(v.size)" in text
    assert "P1.B L1 target({'count': 5})" in text
    assert not render_operations(groups, "target", budget=5)
    records[0][1]["input_scope"] = "excerpt"
    assert not operation_groups(records, archive)
