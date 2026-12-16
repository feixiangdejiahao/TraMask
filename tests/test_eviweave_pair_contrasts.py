from eviweave.pair_contrasts import cross_pair_contrasts


def pair(rank, a, b="", suffix=".ts"):
    def part(code):
        return {"path": "demo" + suffix, "kind": "direct_script", "text": code}

    return {"rank": rank, "A": part(a), "B": part(b)}


def test_transfer_keeps_the_chained_receiver_and_noncontiguous_ranks():
    result = cross_pair_contrasts(
        [
            pair(2, 'endpoint("a").accept(E);'),
            pair(7, "", 'endpoint("a").accept(wrap(E));'),
            pair(9, 'endpoint("b").accept(X);'),
        ]
    )
    assert result["choices"] == [
        {
            "ranks": [2, 7],
            "left": "P2.A@1",
            "right": "P7.B@1",
            "a": 'endpoint("a").accept(E)',
            "b": 'endpoint("a").accept(wrap(E))',
        }
    ]


def test_repeated_fragment_does_not_create_a_new_cross_pair_edit():
    original = pair(1, "obj.parse()", 'obj.parse("enabled")')
    assert not cross_pair_contrasts([original, pair(3, "obj.parse()")])["choices"]


def test_python_trailing_omission_preserves_other_args_and_positions():
    pairs = [pair(1, "f(2)", suffix=".py"), pair(2, 'f(2,mode="x")', suffix=".py")]
    assert cross_pair_contrasts(pairs)["choices"][0]["b"] == 'f(2, mode="x")'
    assert not cross_pair_contrasts([pairs[0], pair(3, "f(0,2)", suffix=".py")])[
        "choices"
    ]


def test_hidden_middle_is_not_added_to_a_menu():
    part = "// content\n" * 200 + "obj.value(2);\n" + "// content\n" * 200
    assert not cross_pair_contrasts([pair(1, part), pair(2, "obj.value(3);")])[
        "choices"
    ]


def test_report_malformed_fragments_and_keep_intact_calls():
    data = cross_pair_contrasts(
        [pair(1, "item.pick(1);\nconst x = "), pair(2, "item.pick(2);")]
    )
    assert data["issues"][0][0] == "P1.A"
    assert data["choices"][0]["a"] == "item.pick(1)"


def test_project_stored_expression_without_moving_the_combination():
    from eviweave.static_variations import concrete_edits

    schema = {
        "children": {"items": {"anyOf": [{"type": "number"}, {"type": "string"}]}}
    }
    proof = {"binding": {"host": {"method": "allows"}}, "composed_schema": schema}
    match = {"origin": "document_recursion", "relation": {"witnesses": [proof]}}
    (line,) = concrete_edits({}, [match])
    assert '"items":{"anyOf":' in line
    assert "allows" in line


def test_reader_edit_projects_the_actual_wrapper_and_retains_the_receiver():
    from eviweave.static_variations import concrete_edits

    code = "const f = () => wrap(value);\nconsole.log(await res.text())"

    def span(s):
        start = code.index(s)
        return [start, start + len(s)]

    part = {"kind": "direct_script", "path": "host.ts", "text": code}
    relation = {
        "donor_read": "json",
        "host_evidence": ["value", "res.text()"],
        "host_site": {
            "wrapper": span("wrap(value)"),
            "value": span("value"),
            "read": span("res.text()"),
            "receiver": "res",
        },
    }
    (line,) = concrete_edits(
        part, [{"origin": "callable_reader", "relation": relation}]
    )
    assert "returning wrap(value) with returning just value" in line
    assert "res.json()" in line
