import pytest

from eviweave.anchors import _parser
from eviweave.validation_programs import recover_validation_programs


def recover(raw, body):
    start = raw.index(body)
    carrier = {'id': 'target', 'source': 'version', 'name': 'TestTarget',
               'start': start, 'end': start + len(body), 'kind': 'formal_test',
               'execution_actions': ['s1_c0']}
    result = recover_validation_programs([carrier], {'version': {
        'path': '/app/receiver_test.go', 'raw': raw}})
    assert result['unresolved'] == []
    program = result['programs'][0]
    assert program['text'] == '\n'.join(raw[a:b].decode() for a, b in program['ranges'])
    assert not _parser('.go').parse(program['text'].encode()).root_node.has_error
    return program['text']


def test_implicit_interface_method_keeps_its_body_and_dependencies_only():
    body = b'func TestTarget() { _ = consume(faultFile{}) }'
    raw = b'''package sample
const fault = "injected"
type failure string
func (f failure) Error() string { return string(f) }
func injected() error { return failure(fault) }
type faultFile struct{}
func (f faultFile) Sync() error { return injected() }
type unrelatedFile struct{}
func (f unrelatedFile) Sync() error { panic("unrelated receiver") }
func Sync() { panic("unrelated package function") }
func consume(f interface { Sync() error }) error { return f.Sync() }
''' + body
    text = recover(raw, body)
    assert 'func (f faultFile) Sync()' in text
    assert 'func injected()' in text and 'const fault' in text
    assert 'func (f failure) Error()' in text
    assert 'unrelated' not in text


@pytest.mark.parametrize('construction', [
    'value := new(file)', 'var value file', 'value := alias{}',
])
def test_pointer_zero_value_and_alias_keep_the_exact_receiver_set(construction):
    body = ('func TestTarget() { ' + construction + '; _ = consume(value) }').encode()
    raw = b'''package sample
type file struct{}
type alias = file
func (f *file) Sync() error { return nil }
func consume(value interface{}) interface{} { return value }
''' + body
    assert 'func (f *file) Sync()' in recover(raw, body)


def test_only_reached_typed_parameter_brings_receiver_methods():
    body = b'func TestTarget() { _ = consume }'
    raw = b'''package sample
type file struct{}
func (f file) Sync() error { return nil }
func consume(value file) interface{} { return value }
type unused struct{}
func (u unused) Sync() error { panic("not passed") }
func ignored(value unused) interface{} { return value }
''' + body
    text = recover(raw, body)
    assert 'func (f file) Sync()' in text
    assert 'not passed' not in text and 'func ignored' not in text


def test_local_type_and_value_shadowing_do_not_import_global_methods():
    body = b'''func TestTarget() {
    type file struct{}
    value := file{}
    _ = value
    global := func() int { return 1 }
    _ = global()
}'''
    raw = b'''package sample
type file struct{}
func (f file) Sync() error { panic("global type") }
type global struct{}
func (g global) Sync() error { panic("shadowed constructor") }
''' + body
    text = recover(raw, body)
    assert 'global type' not in text and 'shadowed constructor' not in text


def test_unused_type_declaration_does_not_expand_its_methods():
    body = b'func TestTarget() { type unused struct{}; _ = 1 }'
    raw = b'''package sample
type unused struct{}
func (u unused) Sync() error { panic("unused nominal value") }
''' + body
    assert 'unused nominal value' not in recover(raw, body)


@pytest.mark.parametrize('method', ['file.Sync', '(*file).Sync'])
def test_method_expression_keeps_the_named_receiver_without_bare_name_matches(method):
    body = ('func TestTarget() { _ = ' + method + ' }').encode()
    raw = b'''package sample
type file struct{}
func (f file) Sync() error { return nil }
type other struct{}
func (o other) Sync() error { panic("other receiver") }
''' + body
    text = recover(raw, body)
    assert 'func (f file) Sync()' in text
    assert 'other receiver' not in text


def test_generic_constructor_binds_the_receiver_base_type():
    body = b'func TestTarget() { _ = box[int]{} }'
    raw = b'''package sample
type box[T any] struct { value T }
func (b *box[T]) Read() T { return b.value }
''' + body
    assert 'func (b *box[T]) Read()' in recover(raw, body)


@pytest.mark.parametrize('embedding', ['leaf', '*leaf', 'alias'])
def test_nested_embedded_type_keeps_promoted_method_and_dependency(embedding):
    body = b'func TestTarget() { _ = consume(outer{}) }'
    raw = ('''package sample
const failure = "write failed"
type leaf struct{}
func (l leaf) Sync() string { return failure }
type alias = leaf
type middle struct{ ''' + embedding + ''' }
type outer struct{ middle }
func consume(value interface{ Sync() string }) string { return value.Sync() }
type unrelated struct{}
func (u unrelated) Sync() string { return "unrelated receiver" }
''').encode() + body
    text = recover(raw, body)
    assert 'func (l leaf) Sync()' in text and 'const failure' in text
    assert 'unrelated receiver' not in text


def test_named_field_and_distinct_defined_type_do_not_promote_base_methods():
    body = b'func TestTarget() { _ = named{}; _ = wrapped{} }'
    raw = b'''package sample
type leaf struct{}
func (l leaf) Sync() string { return "base method" }
type named struct{ value leaf }
type defined leaf
type wrapped struct{ defined }
''' + body
    assert 'base method' not in recover(raw, body)


def test_unused_embedded_container_does_not_pull_its_receiver_method():
    body = b'func TestTarget() { _ = 1 }'
    raw = b'''package sample
type leaf struct{}
func (l leaf) Sync() string { return "unused receiver" }
type outer struct{ leaf }
''' + body
    assert 'unused receiver' not in recover(raw, body)
