from eviweave.observation_scope import compatible, scope_witnesses


def material(header, body):
    text = (header + "\n" + body).encode()
    return {
        "path": "/suite/scopes.ts",
        "name": "unit",
        "text": text.decode(),
        "ranges": [[0, len(text)]],
        "body_range": [len(header.encode()) + 1, len(text)],
    }


def test_sibling_and_nested_results_share_the_imported_receiver_and_the_input_graph():
    header = "import Codec from './impl';"
    sibling = material(
        header,
        """test('unit', () => {
        const codec = new Codec();
        const a = new Leaf();
        const b = new Branch();
        a.data = 'left';
        b.data = 'right';
        const result = codec.get(codec.put({a,b}));
        expect(result.a.data).toEqual('left');
        expect(result.b.data).toBeUndefined();
    })""",
    )
    body = """test('unit', () => {
        const codec = new Codec();
        const input = new Leaf({child: new Branch()});
        const result = codec.get(codec.put(input));
        expect(result.tag).toEqual(1);
        expect(result.child.tag).toEqual(2);
    })"""
    (a,) = scope_witnesses(sibling)
    (b,) = scope_witnesses(material(header, body))
    assert compatible(a, b)
    assert scope_witnesses(material(header, body.replace("new ", "new\t").replace("expect(", "expect ("))) == [b]
    (other,) = scope_witnesses(material(header.replace("./impl", "./different"), body))
    assert not compatible(a, other)
    assert (
        scope_witnesses(
            material(header, body.replace("result.child.tag", "result.other.tag"))
        )
        == []
    )


def test_one_shared_observed_field_connects_distinct_checks_on_a_compatible_input():
    operation = ('events.py', 'bound fixture', 'read')
    batch = ('collection_fields', operation, {'fields': ['key', 'phase'], 'input': 'ab'})
    first = ('single_fields', operation, {'fields': ['key', 'text'], 'inputs': ['b']})
    assert compatible(batch, first)
    assert not compatible(batch, (first[0], operation, {**first[2], 'inputs': ['z']}))
    assert not compatible(batch, (first[0], operation, {**first[2], 'fields': ['source', 'text']}))


def test_go_lookup_follows_the_returned_value_through_reordered_parameters_and_shadowing():
    header = """package scopes
type handle struct{}
func (*handle) Check() {}
type store map[string]*handle
func (s store) Fork() store { return s }
func fetch(key string, s store, fallback *handle) *handle {
    value := s[key]
    return value
}"""
    same = """func unit() {
    var root = store{}
    var first = fetch("left", root, nil)
    var second = fetch("right", root, nil)
    first.Check()
    second.Check()
}"""
    derived = """func unit() {
    var root = store{}
    var next = root.Fork()
    var first = fetch("item", root, nil)
    var second = fetch(`item`, next, nil)
    first.Check()
    second.Check()
}"""

    def scopes(header, body):
        return scope_witnesses({**material(header, body), "path": "/suite/scopes_test.go"})

    (host,) = scopes(header, same)
    (peer,) = scopes(header, derived)
    assert compatible(host, peer)
    assert host[2]["roots"] == ["root", "root"]
    assert peer[2]["derive"] == "Fork"
    assert scopes(header, same.replace('"right"', '`left`')) == []
    assert scopes(header.replace("return value", "_ = value\n    return fallback"), same) == []
    assert scopes(header.replace("return value", "if fallback != nil { return fallback }; return value"), same) == []
    shadowed = same.replace('var second =', '{ var root = store{}\n var second =')
    assert scopes(header, shadowed.replace("second.Check()", "second.Check() }")) == []


def test_go_lookup_rejects_an_unused_lookup_argument_in_the_original_trailing_positions():
    body = """func unit() {
        owner := map[string]*item{}
        left := read(owner, "a")
        right := read(owner, "b")
        left.Use()
        right.Use()
    }"""
    header = """package scopes
type item struct{}
func (*item) Use() {}
func read(owner map[string]*item, key string) *item {
    _ = owner[key]
    return &item{}
}"""
    p = {**material(header, body), "path": "/suite/scopes_test.go"}
    assert scope_witnesses(p) == []
