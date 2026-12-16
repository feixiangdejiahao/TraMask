from eviweave.sibling_default_calls import default_crossings
from eviweave.static_variations import variations


def test_missing_configuration_is_omitted_at_the_factory_only():
    signature = "build(opts: Options = {}) { return opts }"
    explicit = "x.build({mode: 'abc'})"
    sibling = "x.inspect()"
    argument = "({keys: [1, 2]})"
    text = (
        f"class Sample {{ {signature} }}\n"
        f"{explicit}.read{argument}\n{sibling}.read{argument}\n"
    )

    def site(name, expression):
        start = text.index(expression)
        return {
            "name": name,
            "method": name,
            "source": "source",
            "range": [start, start + len(expression)],
        }

    link = {
        "A": "A",
        "source": "source",
        "receiver_method_roots": [site("build", signature)],
        "calls": [site("build", explicit), site("inspect", sibling)],
    }
    (relation,) = default_crossings(
        link, {"source": {"path": "source.ts", "text": text}}, {}
    )
    (hint,) = variations([], [], [{"origin": "default_contrast", "relation": relation}])
    assert f"build({{mode: 'abc'}}).read{argument}" in hint
    assert f"build().read{argument}" in hint
    assert "build({})" not in hint


def test_ports_and_result_reads_stay_separate_from_local_value_bindings():
    uses = [
        {"provider": "make", "target": target, "slot": "arg1"}
        for target in ("parse", "print")
    ]
    edges = [{"relation": "local_input_or_receiver_binding", "uses": uses}]
    contexts = ((("result", (1,)), ("arg0", (3,))), (("result", (2,)), ("arg0", (4,))))
    cell = {"target": "parse", "atom": ("context_pair", "make", ("arg1",), contexts)}
    hints = variations(edges, [{"new_relations": [cell]}], [])
    assert any("make near parse(arg1)" in s and "arg0, result use" in s for s in hints)
    assert all("swap" not in s for s in hints)
    assert all(
        any(f"{op}.arg1 may depend on make" in s for s in hints)
        for op in ("parse", "print")
    )
    assert all("parse" not in s or "print" not in s for s in hints)
    match = {
        "origin": "same_operation_and_source_connections",
        "relation": {
            "context_differences": [
                {
                    "operation": "make",
                    "target": "parse",
                    "ports": ["arg1"],
                    "varies": ["arg0", "result"],
                }
            ]
        },
    }
    assert variations(edges, [], [match]) == hints


def test_exit_keeps_activation_and_observation_ahead_of_generic_connections():
    exit_edge = {
        "relation": "same_receiver_operation_different_exits",
        "target": ["lib.py", "Store", "scan"],
        "existing_uses": {
            "normal": {"activation": "list"},
            "exceptional": {"historic_guard": "ReadError"},
        },
        "same_constructor_settings": [[["arg0"], "1"]],
        "reads_missing_after_exceptional_exit": ["closed"],
    }
    ordinary = {
        "relation": "local_input_or_receiver_binding",
        "uses": [
            {"provider": "builder", "target": f"consume{i}", "slot": "receiver"}
            for i in range(9)
        ],
    }
    hints = variations([ordinary, exit_edge], [], [])
    assert len(hints) == 6
    assert all(
        s in hints[0]
        for s in ("arg0=1", "list", "scan", "ReadError", "closed", "before cleanup")
    )
    assert variations([], [], []) == []


def test_named_targets_without_ports_retain_all_distinct_argument_positions():
    roles = sorted(f"arg{i}" for i in range(12))
    contexts = (tuple((s, (1,)) for s in roles), ())
    cells = [
        {"target": target, "atom": ("context_pair", "start", (), contexts)}
        for target in (
            ("public_option", "--interval"),
            ("public_fields", ["ttl", "size"]),
        )
    ]
    (hint,) = variations([], [{"new_relations": cells}], [])
    assert all(s in hint for s in ["start", "--interval", "ttl", "size", "arg0..arg11"])
    cells[0]["atom"] = ("context_pair", "start", (), (contexts[0][1:3], ()))
    (sparse,) = variations([], [{"new_relations": cells[:1]}], [])
    assert "arg1, arg10" in sparse and ".." not in sparse


def test_embedded_program_is_the_input_and_its_driver_is_not_a_replacement():
    use = {"provider": "dump", "target": "embedded:yield", "slot": "input_program"}
    edge = {"relation": "local_input_or_receiver_binding", "uses": [use]}
    contexts = ((("arg0", (1,)),), (("arg0", (2,)),))
    cell = {
        "target": "embedded:yield",
        "atom": ("context_pair", "print", ("input_program",), contexts),
    }
    (hint,) = variations([edge], [{"new_relations": [cell]}], [])
    assert "yield" in hint and "same driver" in hint
    assert "print" not in hint and "dump" not in hint


def test_reference_sites_and_alternative_position_remain_distinct():
    witness = {
        "binding": {
            "host": {"ref": "#/A", "method": "read", "site": ["A", "links", "items"]},
            "donor": {
                "ref": "#/B",
                "site": ["B", "oneOf", 0, "next"],
                "scalar_path": ["B", "oneOf", 1],
                "scalar": {"type": "null"},
            },
        }
    }
    match = {"origin": "document_recursion", "relation": {"witnesses": [witness]}}
    (hint,) = variations([], [], [match])
    assert all(
        s in hint
        for s in ("#/A", "A.links.items", "#/B", "B.oneOf.0.next", "B.oneOf.1")
    )
    assert "A.links.items.oneOf" not in hint
