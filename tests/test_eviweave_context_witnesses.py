from test_eviweave_context_pair_frames import example
from test_eviweave_context_pair_selection import experiment
from test_eviweave_local_return_provenance import material, project

from eviweave.operation_contexts import locate_contexts, operation_sites
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import rank_uniform_materials
from eviweave.validation_use import candidate_rows


def directed(data):
    for c in data["contrasts"]:
        for h in c["hosts"]:
            for d in c["donors"]:
                yield {**c, "host": data["sources"][h], "donor": data["sources"][d]}


def test_marginal_sources_keep_internal_and_reverse_transfers_separate():
    programs, projection, pairs = experiment(
        [
            "v = target('first')\nprint(v)\nv = target(False)\nprint(v)\n",
            "v = target({'mode': 3})\nprint(v)\n",
        ]
    )
    args = programs, [0], pairs, projection
    before = rank_uniform_materials(*args, relation_unit="context_pair", budget=1)
    result = rank_uniform_materials(
        *args, relation_unit="context_pair", budget=1, record_contexts=True
    )
    (support,) = result["evidence"]
    witnesses = list(directed(support.pop("context_witnesses")))
    assert result == before
    host, donor = (p["id"] for p in programs)
    assert {(w["host"]["program"], w["donor"]["program"]) for w in witnesses} == {
        (host, host),
        (host, donor),
        (donor, host),
    }
    assert {tuple(w["varies"]) for w in witnesses} == {("arg0",)}
    texts = {p["id"]: p["text"].encode() for p in programs}

    def expression(source):
        (span,) = source["operation_ranges"]
        return texts[source["program"]][slice(*span)].decode()

    assert {
        expression(w["host"]) for w in witnesses if w["donor"]["program"] == donor
    } == {"target('first')", "target(False)"}


def test_unrooted_donor_has_a_concrete_site_without_becoming_the_host():
    programs, projection, pairs = experiment(["target(1)\n", "target(False)\n"])
    projection["programs"][1]["target"][0]["targets"] = ()
    result = rank_uniform_materials(
        programs,
        [0],
        pairs,
        projection,
        relation_unit="context_pair",
        budget=1,
        record_contexts=True,
    )
    (witness,) = directed(result["evidence"][0]["context_witnesses"])
    assert witness["host"]["program"] == programs[0]["id"]
    assert witness["donor"]["program"] == programs[1]["id"]


def test_composed_donor_points_to_the_actual_frame_offer():
    programs, projection, pairs, frames = example()
    result = rank_uniform_materials(
        programs,
        [0],
        pairs,
        projection,
        relation_unit="context_pair",
        budget=1,
        pair_frames=frames,
        record_contexts=True,
    )
    (relation,) = candidate_rows(programs, result["choices"], result["evidence"])
    sites = {p["id"]: operation_sites(program_profile(p)) for p in programs}
    (witness,) = directed(locate_contexts(relation, sites))
    frame = witness["donor"]["frame"]
    assert witness["host"]["program"] == frame["host"]["program"]
    assert frame["proposal"] == frames[0][0]["receipt"]["proposal"]


def test_shared_producer_keeps_the_outer_callers_without_expanding_their_product():
    program = material(
        "func build(v bool)*DB{return Acquire(v)}\n"
        "func check(){ a:=build(true);a.Observe();b:=build(false);b.Observe();"
        "c:=build(true);c.Observe() }"
    )
    profiles, projection = project([program])
    result = rank_uniform_materials(
        [program],
        [0],
        [],
        projection,
        relation_unit="context_pair",
        budget=1,
        record_contexts=True,
    )
    (support,) = result["evidence"]
    (relation,) = candidate_rows([program], result["choices"], result["evidence"])
    data = locate_contexts(relation, {program["id"]: operation_sites(profiles[0])})
    returned = [s for s in data["sources"] if "return_provenance" in s]
    assert len({tuple(s["sites"]) for s in returned}) == 1
    assert all(s["sites"] and not s["unresolved_ranges"] for s in returned)
    callers = [s["return_provenance"]["call_context"][0] for s in returned]
    assert len({tuple(c["call_range"]) for c in callers}) == 3
    assert any(len(g["hosts"]) == 2 for g in data["contrasts"])
    assert {g["host_side"] for g in data["contrasts"]} == {0, 1}
    for g in data["contrasts"]:
        assert support["new_relations"][g["relation_index"]]["target"] == g["target"]


def test_a_shared_profile_retains_omission_and_explicit_none_at_distinct_byte_offsets():
    text = "label = '测试'\nobj.read()\nobj.read(None)\nobj.read()\n"
    data = operation_sites(
        program_profile({"path": "probe.py", "kind": "direct_script", "text": text})
    )
    raw = text.encode()
    calls = [s for s in data["sites"] if s["api"] == "read"]
    assert [raw[slice(*s["range"])] for s in calls] == [
        b"obj.read()",
        b"obj.read(None)",
        b"obj.read()",
    ]
    assert [any(i["slot"] == "arg0" for i in s["inputs"]) for s in calls] == [
        False,
        True,
        False,
    ]
