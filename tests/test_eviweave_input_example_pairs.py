from eviweave.input_example_pairs import contains, select, split_examples, tokens


def test_example_renaming_preserves_calls_members_and_repeated_operand():
    pattern = tokens("sink(item.key, item)")
    assert not contains(tokens("sink(row)"), ())
    assert contains(tokens("x = sink(row.key, row)"), pattern)
    assert not contains(tokens("sink(row.key, other)"), pattern)
    assert not contains(tokens("sink(row.id, row)"), pattern)
    assert not contains(tokens("other(row.key, row)"), pattern)


def test_only_cooccurrence_in_one_input_at_the_same_port_blocks_a_pair():
    sites = [
        ("A", "source", {"array"}),
        ("B", "source", {"default"}),
        ("C", "source", {"array"}),
        ("C", "source", {"default"}),
        ("A", "unrelated", {"array", "default"}),
    ]
    domain = [("A", "B", ["source"]), ("B", "A", ["unrelated"])]
    assert split_examples(sites, domain) == {("A", "B"): {("source", "array", "default")}}
    assert not split_examples([*sites, ("D", "source", {"default", "array"})], domain)


def test_shortest_witness_does_not_spend_budget_twice_on_the_same_examples():
    first = ("source", "array", "default")
    second = ("source", "key", "rename")
    offers = [
        {"A": "A", "B": "B1", "combinations": [first]},
        {"A": "A", "B": "B2", "combinations": [first]},
        {"A": "A", "B": "B3", "combinations": [second]},
    ]
    chosen = select(offers, {"A": 4, "B1": 10, "B2": 5, "B3": 8})
    assert [r["B"] for r in chosen] == ["B2", "B3"]
