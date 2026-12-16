import pytest

from eviweave.anchors import _parser
from eviweave.program_bindings import GoBindings, JavaScriptBindings


def parsed(source):
    raw = source.encode()
    root = _parser(".go").parse(raw).root_node
    assert not root.has_error
    bindings = GoBindings(raw, root)
    nodes, pending = [], [root]
    while pending:
        node = pending.pop()
        nodes.append(node)
        pending.extend(reversed(node.named_children))

    def at(text, kind=None, occurrence=0):
        return [node for node in nodes
                if raw[node.start_byte:node.end_byte].decode() == text
                and (kind is None or node.type == kind)][occurrence]

    return bindings, at


@pytest.mark.parametrize('suffix', ['.js', '.ts'])
def test_class_declaration_shadows_import_in_its_lexical_block(suffix):
    raw = b'import { Base } from "api"; { class Base extends factory() {} consume(Base); } consume(Base);'
    root = _parser(suffix).parse(raw).root_node
    assert not root.has_error
    binder = JavaScriptBindings(raw, root)
    pending, calls, declaration = [root], [], None
    while pending:
        node = pending.pop()
        pending.extend(node.named_children)
        if node.type == 'class_declaration':
            declaration = node
        if node.type == 'call_expression' and node.child_by_field_name('function').text == b'consume':
            calls.append(node)
    inner, outer = sorted(calls, key=lambda node: node.start_byte)
    assert binder.key('Base', inner) == binder.key('Base', declaration, declaration=True)
    assert binder.key('Base', inner) != binder.key('Base', outer)
    assert binder.key('Base', outer) == (*binder.file, 'Base')


def test_typescript_type_annotation_does_not_declare_a_runtime_local():
    raw = b'import { Item } from "api"; function check(value: Item) { consume(value); }'
    root = _parser('.ts').parse(raw).root_node
    assert not root.has_error
    binder = JavaScriptBindings(raw, root)
    function = next(node for node in root.named_children if node.type == 'function_declaration')
    body = function.child_by_field_name('body')
    assert binder.key('value', body) != (*binder.file, 'value')
    assert binder.key('Item', body) == (*binder.file, 'Item')


def test_nested_go_short_declaration_leaves_outer_receiver_binding_intact():
    bindings, at = parsed("package p\nfunc check(){ v := NewVM(`source()`); "
                          "if enabled { v := NewVM(`unrelated()`); inner(v) }; outer(v) }")
    outer = bindings.key("v", at("v := NewVM(`source()`)"), declaration=True)
    inner = bindings.key("v", at("v := NewVM(`unrelated()`)"), declaration=True)
    assert inner != outer
    assert bindings.key("v", at("inner(v)")) == inner
    assert bindings.key("v", at("outer(v)")) == outer


def test_declaration_rhs_resolves_outer_binding_and_same_block_reuses_binding():
    bindings, at = parsed("package p\nfunc check(){ x := first(); x, y := pair(x); "
                          "if x := next(x); ready(x) { use(x) }; after(x); "
                          "{ var x = copy(x); local(x); x = update(x); final(x) } }")
    outer = bindings.key("x", at("x := first()"), declaration=True)
    assert bindings.key("x", at("x, y := pair(x)"), declaration=True) == outer
    assert bindings.key("x", at("pair(x)")) == outer
    guarded = bindings.key("x", at("x := next(x)"), declaration=True)
    assert guarded != outer
    assert bindings.key("x", at("next(x)")) == outer
    assert bindings.key("x", at("ready(x)")) == guarded
    assert bindings.key("x", at("use(x)")) == guarded
    assert bindings.key("x", at("after(x)")) == outer
    local = bindings.key("x", at("x = copy(x)", "var_spec"), declaration=True)
    assert bindings.key("x", at("copy(x)")) == outer
    assert bindings.key("x", at("local(x)")) == local
    assert bindings.key("x", at("update(x)")) == local
    assert bindings.key("x", at("final(x)")) == local


def test_constant_spec_rhs_uses_outer_name_and_nested_constant_scope_ends_with_block():
    bindings, at = parsed('''package p
const x = 7
func check() {
    before(x)
    const x = x + 1
    after(x)
    {
        const x = x + 2
        inside(x)
    }
    outside(x)
}
''')
    package = (*bindings.file, 'x')
    local = bindings.key('x', at('x = x + 1', 'const_spec'), declaration=True)
    inner = bindings.key('x', at('x = x + 2', 'const_spec'), declaration=True)
    assert len({package, local, inner}) == 3
    assert bindings.key('x', at('before(x)')) == package
    assert bindings.key('x', at('x + 1')) == package
    assert bindings.key('x', at('after(x)')) == local
    assert bindings.key('x', at('x + 2')) == local
    assert bindings.key('x', at('inside(x)')) == inner
    assert bindings.key('x', at('outside(x)')) == local


def test_grouped_and_multiple_constants_become_visible_after_each_complete_spec():
    bindings, at = parsed('''package p
const seed = 1
func check() {
    const (
        a = seed
        seed = a + 1
        b = seed + 1
    )
    use(a, b, seed)
    {
        const u, seed = seed, a
        inside(u, seed)
    }
    outside(seed)
}
''')
    a = bindings.key('a', at('a = seed', 'const_spec'), declaration=True)
    seed = bindings.key('seed', at('seed = a + 1', 'const_spec'), declaration=True)
    inner = bindings.key('seed', at('u, seed = seed, a', 'const_spec'), declaration=True)
    assert bindings.key('seed', at('seed', 'identifier', occurrence=2)) == (*bindings.file, 'seed')
    assert bindings.key('a', at('a + 1')) == a
    assert bindings.key('seed', at('seed + 1')) == seed
    assert bindings.key('seed', at('seed, a', 'expression_list')) == seed
    assert bindings.key('seed', at('inside(u, seed)')) == inner
    assert bindings.key('seed', at('outside(seed)')) == seed


def test_parameters_receivers_and_named_results_share_the_function_body_scope():
    bindings, at = parsed("package p\nfunc (s *Store) check(x int, rest ...int) (result int, err error) { "
                          "x, y := pair(x); result = x+y; use(s, x, rest, result, err); "
                          "f := func(x int) (result int) { x, z := other(x); result = x+z; "
                          "nested(x, result); return }; _ = f; return }")
    x = bindings.key("x", at("x int", occurrence=0), declaration=True)
    result = bindings.key("result", at("result int", occurrence=0), declaration=True)
    assert bindings.key("x", at("x, y := pair(x)"), declaration=True) == x
    assert bindings.key("x", at("pair(x)")) == x
    for name, declaration in [("s", "s *Store"), ("rest", "rest ...int"),
                              ("result", "result int"), ("err", "err error")]:
        assert bindings.key(name, at("use(s, x, rest, result, err)")) == bindings.key(
            name, at(declaration), declaration=True)
    inner_x = bindings.key("x", at("x int", occurrence=1), declaration=True)
    inner_result = bindings.key("result", at("result int", occurrence=1), declaration=True)
    assert inner_x != x and inner_result != result
    assert bindings.key("x", at("x, z := other(x)"), declaration=True) == inner_x
    assert bindings.key("x", at("other(x)")) == inner_x
    assert bindings.key("result", at("nested(x, result)")) == inner_result


def test_inner_short_declaration_shadows_parameter_only_after_its_rhs():
    bindings, at = parsed("package p\nfunc check(x int){ "
                          "if enabled { x := next(x); inner(x) }; outer(x) }")
    parameter = bindings.key("x", at("x int"), declaration=True)
    local = bindings.key("x", at("x := next(x)"), declaration=True)
    assert parameter != local
    assert bindings.key("x", at("next(x)")) == parameter
    assert bindings.key("x", at("inner(x)")) == local
    assert bindings.key("x", at("outer(x)")) == parameter


def test_local_type_name_is_visible_in_its_recursive_definition_and_ends_with_block():
    bindings, at = parsed("package p\ntype Shape struct{}\nfunc check(){ before(Shape{}); "
                          "type Shape struct{ next *Shape }; var current Shape; "
                          "{ type Shape struct{ other *Shape }; var inner Shape; useInner(inner) }; "
                          "useLocal(current) }")
    outer = (*bindings.file, "Shape")
    local = bindings.key("Shape", at("Shape struct{ next *Shape }"), declaration=True)
    inner = bindings.key("Shape", at("Shape struct{ other *Shape }"), declaration=True)
    assert len({outer, local, inner}) == 3
    assert bindings.key("Shape", at("before(Shape{})")) == outer
    assert bindings.key("Shape", at("*Shape", occurrence=0)) == local
    assert bindings.key("Shape", at("current Shape")) == local
    assert bindings.key("Shape", at("*Shape", occurrence=1)) == inner
    assert bindings.key("Shape", at("inner Shape")) == inner
    assert bindings.key("Shape", at("useLocal(current)")) == local


def test_go_type_parameters_have_owner_scopes_in_constraints_signatures_and_bodies():
    bindings, at = parsed('''package p
type T struct{}
type Box[T interface { Pair(T) }] struct { Value T }
func helper[T interface { Pair(T) }](value T) T { use(value); return value }
func (box *Box[U]) method(value U) U { use(value); return value }
func outside(value T) { use(value) }
''')
    package = (*bindings.file, 'T')
    type_scope = bindings.key('T', at('Value T'))
    function_scope = bindings.key('T', at('value T', 'parameter_declaration', occurrence=0))
    assert len({package, type_scope, function_scope}) == 3
    assert bindings.key('T', at('Pair(T)', 'method_elem', occurrence=0)) == type_scope
    assert bindings.key('T', at('Pair(T)', 'method_elem', occurrence=1)) == function_scope
    assert bindings.key('T', at('value T', 'parameter_declaration', occurrence=1)) == package
    assert bindings.key('Box', at('Box[T interface { Pair(T) }] struct { Value T }'), declaration=True) == (*bindings.file, 'Box')
    receiver_scope = bindings.key('U', at('value U', 'parameter_declaration'))
    assert receiver_scope[:-1] != bindings.file
    assert bindings.key('U', at('U', 'type_identifier', occurrence=0)) == receiver_scope


def test_for_and_range_bindings_do_not_escape_and_plain_range_assignment_reuses_outer():
    bindings, at = parsed("package p\nfunc check(){ x := first(); "
                          "for x := next(x); ready(x); x++ { loop(x) }; after(x); "
                          "for x := range items { ranged(x) }; "
                          "for x = range items { assigned(x) }; final(x) }")
    outer = bindings.key("x", at("x := first()"), declaration=True)
    loop = bindings.key("x", at("x := next(x)"), declaration=True)
    assert bindings.key("x", at("next(x)")) == outer
    assert bindings.key("x", at("ready(x)")) == loop
    assert bindings.key("x", at("loop(x)")) == loop
    assert bindings.key("x", at("after(x)")) == outer
    ranged = bindings.key("x", at("x := range items"), declaration=True)
    assert ranged != loop and ranged != outer
    assert bindings.key("x", at("ranged(x)")) == ranged
    assert bindings.key("x", at("assigned(x)")) == outer
    assert bindings.key("x", at("final(x)")) == outer


def test_switch_cases_and_select_receive_have_separate_lexical_bindings():
    bindings, at = parsed("package p\nfunc check(){ x := first(); "
                          "switch x := next(x); x { case 1: x := copy(x); one(x); "
                          "case 2: two(x) }; "
                          "select { case x := <-channel: received(x); "
                          "case channel <- x: sent(x); default: fallback(x) }; after(x) }")
    outer = bindings.key("x", at("x := first()"), declaration=True)
    switched = bindings.key("x", at("x := next(x)"), declaration=True)
    case = bindings.key("x", at("x := copy(x)"), declaration=True)
    assert bindings.key("x", at("next(x)")) == outer
    assert bindings.key("x", at("copy(x)")) == switched
    assert bindings.key("x", at("one(x)")) == case
    assert bindings.key("x", at("two(x)")) == switched
    received = bindings.key("x", at("x := <-channel"), declaration=True)
    assert received not in {outer, switched, case}
    assert bindings.key("x", at("received(x)")) == received
    for call in ("sent(x)", "fallback(x)", "after(x)"):
        assert bindings.key("x", at(call)) == outer


def test_type_switch_guard_alias_belongs_to_each_case_and_not_its_rhs():
    bindings, at = parsed("package p\nfunc check(){ x := first(); "
                          "switch x := value(x).(type) { case int: integer(x); "
                          "case string: stringValue(x); default: other(x) }; after(x) }")
    outer = bindings.key("x", at("x := first()"), declaration=True)
    assert bindings.key("x", at("value(x)")) == outer
    keys = {bindings.key("x", at(call)) for call in
            ("integer(x)", "stringValue(x)", "other(x)")}
    assert len(keys) == 3 and outer not in keys
    assert bindings.key("x", at("integer(x)")) == bindings.key(
        "x", at("case int: integer(x);"), declaration=True)
    assert bindings.key("x", at("after(x)")) == outer


def test_member_store_does_not_declare_names_and_free_names_keep_file_keys():
    bindings, at = parsed("package p\nvar global = external\n"
                          "func first(){ obj := New(); obj.field = value; "
                          "{ obj.field = another }; use(obj, field, external, global) }\n"
                          "func second(){ use(external, global) }")
    obj = bindings.key("obj", at("obj := New()"), declaration=True)
    assert bindings.key("obj", at("use(obj, field, external, global)")) == obj
    for name in ("external", "global"):
        first = bindings.key(name, at("use(obj, field, external, global)"))
        second = bindings.key(name, at("use(external, global)"))
        assert first == second == (*bindings.file, name)
    assert bindings.key("field", at("use(obj, field, external, global)")) == (*bindings.file, "field")


def test_s059_decode_inner_ok_cannot_reach_outer_reader_false_observation():
    # Reduced from /app/batch_test.go::TestBatchIngestSSTWithBlobs in the pilot.
    bindings, at = parsed("package p\nfunc check(){ r := Reader(); "
                          "for _, expected := range entries { "
                          "kind, key, value, ok, err := r.Next(); seen(ok); "
                          "if expected.blobFileIDs == nil { empty(value) } else { "
                          "blobIDs, ok := DecodeBlobFileIDs(value); require.True(t, ok); "
                          "equal(expected.blobFileIDs, blobIDs) }; _ = kind; _ = key; _ = err }; "
                          "_, _, _, ok, err := r.Next(); require.False(t, ok); _ = err }")
    reader = bindings.key("ok", at("kind, key, value, ok, err := r.Next()"), declaration=True)
    decoded = bindings.key("ok", at("blobIDs, ok := DecodeBlobFileIDs(value)"), declaration=True)
    after_loop = bindings.key("ok", at("_, _, _, ok, err := r.Next()"), declaration=True)
    assert len({reader, decoded, after_loop}) == 3
    assert bindings.key("ok", at("seen(ok)")) == reader
    assert bindings.key("ok", at("require.True(t, ok)")) == decoded
    assert bindings.key("ok", at("require.False(t, ok)")) == after_loop
