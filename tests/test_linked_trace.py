from eviweave.linked_trace import discovery_input, static_hints


def test_same_utility_does_not_connect_consumers():
    hints = static_hints(
        [
            {
                "relation": "same_operation_name_in_static_profiles",
                "calls": [{"name": "trim"}],
            },
            {
                "relation": "local_input_or_receiver_binding",
                "uses": [
                    {"provider": "trim", "target": "format", "slot": "arg0"},
                    {"provider": "trim", "target": "validate", "slot": "arg0"},
                ],
            },
        ],
        [],
        [],
    )
    assert "shared name trim" in hints
    assert all(f"local trim -> {op}.arg0" in hints for op in ("format", "validate"))
    assert not any("format -> validate" in fact for fact in hints)


def test_symmetric_pair_retains_only_changed_roles():
    old = [["receiver", [1]], ["arg0", [2]], ["result", [3]]]
    new = [["receiver", [1]], ["arg0", [4]], ["result", [3]]]

    def evidence(a, b):
        return {
            "new_relations": [
                {"target": "parse", "atom": ["context_pair", "make", ["arg0"], [a, b]]}
            ]
        }

    hints = static_hints([], [evidence(old, new), evidence(new, old)], [])
    assert len(hints) == 1
    assert hints[0] == "make at parse(arg0) varies in arg0"


def test_observation_and_specialized_match_reach_only_the_linked_arm():
    edge = {
        "relation": "same_receiver_operation_different_exits",
        "target": ["src", "Stream", "read"],
        "reads_missing_after_exceptional_exit": ["closed"],
    }
    origin = {
        "origin": "default_contrast",
        "relation": {
            "method": "open",
            "observer": "read",
            "default_source": {"source": "internal-path"},
        },
    }
    hint = static_hints([edge], [], [origin])
    material = ("request", "shared uses", "change")
    system, linked = discovery_input(*material, {4: hint})
    plain_system, plain = discovery_input(*material, {})
    assert system == plain_system
    assert "P4 | " in linked and "read reads on normal exit only: closed" in linked
    assert "default_contrast" in linked and "internal-path" not in linked
    assert "closed" not in plain and "default_contrast" not in plain
    assert all(text in plain and text in linked for text in material)


def test_joint_discovery_preserves_common_setup_and_trace_identity():
    from eviweave.linked_trace import (
        history_blocks,
        path_hints,
        suggestions,
        trace_input,
    )

    checks = "[step 12, runner]\nopen_and_read()\n\n[step 12, edit 6 -> 12, runner]\n-print(stream.closed)"
    edge = {
        "relation": "same_receiver_operation_different_exits",
        "target": ["file.py", "Stream", "chunks"],
        "existing_uses": {
            "normal": {"activation": "list"},
            "exceptional": {"historic_guard": "ParseError"},
        },
        "same_constructor_settings": [["encoding", "UTF-8"]],
        "reads_missing_after_exceptional_exit": ["closed"],
    }
    pair = {
        "rank": 4,
        "A": {"path": "one.py", "text": "print(stream.closed)"},
        "B": {"path": "two.py", "text": "list(stream.chunks())"},
    }
    evidence = {
        "pairs": [pair],
        "check_blocks": history_blocks(checks),
        "hints": {4: path_hints([edge], [], [])},
    }
    _, text = trace_input(
        {"issue": "Support chunks", "submitted_patch": ""}, evidence, []
    )
    assert "C2 [step 12, edit 6 -> 12, runner]" in text
    hint = next(x for x in text.splitlines() if x.startswith("P4 |"))
    assert all(x in hint for x in ("UTF-8", "list", "ParseError", "chunks", "closed"))
    answer = {
        "uses": [
            {"pair": 4, "check": 2, "use": "observe closed after parsing"},
            {"pair": 6, "check": 12, "use": "an uncited hypothesis"},
        ]
    }
    observed, unbound = suggestions(answer, evidence)
    assert (observed["pair"], observed["check"], observed["step"]) == (4, 2, 12)
    assert (unbound["pair"], unbound["check"], unbound["step"]) == (0, 0, 0)


def test_live_search_results_reach_the_joint_prompt_without_ranking_internals():
    from eviweave.linked_trace import path_hints

    match = {
        "origin": "same_operation_and_source_connections",
        "relation": {
            "context_differences": [
                {
                    "operation": "parse",
                    "target": "read",
                    "ports": ["receiver"],
                    "varies": ["arg1", "result"],
                }
            ],
            "marginal_gain": 0.77,
        },
    }
    hints = path_hints([], [], [match])
    assert hints == ["parse at read(receiver) varies in arg1,result"]


def test_direct_ranking_preserves_omission_and_identifies_a_single_check():
    from eviweave.linked_trace import direct_experiments

    evidence = {
        "pairs": [{"rank": 8}],
        "check_blocks": ["[step 13, runner]\nf(1)", "[step 13, runner]\nf(2)"],
    }
    row = {
        "pair": 8,
        "check": 2,
        "use": "mode always explicit",
        "operation": "f on 2",
        "rows": ["f(2)", "f(2, mode='a')"],
        "read": "value",
    }
    result = direct_experiments({"uses": [row, dict(row, read="")]}, evidence)
    first, invalid = result
    assert first["steps"] == [13] and first["basis"][0]["check"] == 2
    assert first["pair_ranks"] == [8] and first["change"] == "f(2)\nf(2, mode='a')"
    assert first["read"] == "value" and "invalid" in invalid
