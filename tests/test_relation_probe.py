import json

from eviweave.relation_probe import prompt, relation_record

GENERAL = "same_operation_and_source_connections"


def test_frame_coordinates_recover_the_actual_nested_edit_after_a_gap():
    from test_eviweave_input_contexts import graft, material

    from eviweave.input_contexts import extract_input_contexts

    def program(body):
        prefix = "// 用法"
        gap = "\n// omitted before parsing\n"
        start = len((prefix + gap).encode())
        source = prefix + gap + body
        data = material(
            prefix + "\n" + body,
            source_text=source,
            ranges=[[0, len(prefix.encode())], [start, len(source.encode())]],
        )
        return data[0], extract_input_contexts(*data)

    left, host = program("const r = consume(<article label='猫'/>); print(r.value);")
    right, donor = program("consume(<aside><article/></aside>);")
    (proposal,) = graft(host, donor)
    assert (
        proposal["edit"]["hole"]["source_ranges"][0]
        != proposal["edit"]["hole"]["range"]
    )
    value = relation_record(
        GENERAL, {"source_frames": [{"proposal": proposal}]}, left, right, []
    )["input_context_graft"]
    (plan,) = value["edits"]
    parts = value["nodes"]
    assert parts[plan["parent"]] == "<aside><article/></aside>"
    assert parts[plan["hole"]] == "<article/>"
    assert parts[plan["replacement"]] == "<article label='猫'/>"
    assert plan["preserved_observer_ranges"]
    assert all(
        left["text"].encode()[slice(*r)].decode() in "print(r.value)"
        for r in plan["preserved_observer_ranges"]
    )


def test_static_projection_keeps_the_value_and_wrapper_without_deciding_which_to_remove():
    text = "v = pack(值)\nres.read()"
    rel = {
        "host_site": {
            "wrapper": [4, 13],
            "value": [9, 12],
            "read": [14, 24],
            "receiver": "res",
        },
        "source_read": "read",
        "donor_read": "raw",
        "port": ["open"],
        "donor_evidence": ["v"],
    }
    left = {"path": "src/a.py", "name": "experiment", "text": text, "parts": []}
    right = {"path": "src/b.py", "name": "comparison", "text": "res.raw()", "parts": []}
    r = relation_record("callable_reader", rel, left, right, [])
    args = ([left, right], {}, "tests/test_case.py", "pytest")
    baseline = prompt(*args, None)
    static = prompt(*args, r)
    base, facts = static.split("\n\nSTATIC MATCH\n")
    assert base == baseline
    assert json.loads(facts)["callable_reader"]["host_site"] == {
        "wrapper": "pack(值)",
        "value": "值",
        "read": "res.read()",
    }


def test_two_positions_are_not_collapsed_just_because_the_api_matches():
    pair = {"ranges": [[1, 5]], "text": "f(x)"}
    receipts = [
        {
            "atom": ["source_definition"],
            "receipt": {"api": "f"},
            "target": "read",
            "port": p,
        }
        for p in ("a", "b", "a")
    ]
    record = relation_record(
        GENERAL, {"source_frames": [], "source_relations": receipts}, pair, pair, []
    )
    assert [s["slot"] for s in record["source_relations"]] == ["a", "b"]


def test_source_path_and_shared_state_have_distinct_witnesses():
    left = {"ranges": [[21, 29]], "text": "f(猫,2)"}
    right = {"ranges": [[11, 15]], "text": "f(x)"}
    caller = {
        "atom": ["source_caller", "wrapper.go", "wrap"],
        "target": "pkg.f",
        "port": "invocation",
        "receipt": {
            "A_call": {"range": [21, 29]},
            "B_call": {"range": [11, 15]},
            "shared_definition": {"name": "f"},
        },
    }
    plan = {
        "atom": ["state_consumer_plan", "trim", "Parser", [], []],
        "target": "run",
        "port": "receiver",
        "receipt": {
            "material": {
                "donor_configuration": "merge",
                "shared_typed_fields": ["Node.child"],
            }
        },
    }
    path, state = relation_record(
        GENERAL,
        {"source_frames": [], "source_relations": [caller, plan]},
        left,
        right,
        [],
    )["source_relations"]
    assert (path["A_call"], path["B_call"]) == ("f(猫,2)", "f(x)")
    assert path["shared_definition"] == "f"
    assert state["donor_configuration"] == "merge"
    assert state["shared_typed_fields"] == ["Node.child"]
    assert "api" not in state
