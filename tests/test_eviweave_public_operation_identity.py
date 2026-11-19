import hashlib

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.public_operation_identity import _MethodIndex, bind_public_method_identities
from eviweave.source_parameter_relations import _nodes
from eviweave.uniform_material_selection import project_material_ports


TARGET = 'package p\ntype Target struct{}\nfunc (t *Target) String() string { return "target" }\n'
FOREIGN = '''package p
type Other struct{}
func (o *Other) String() string { return "other" }
type Alias = Other
type Wrapper struct { Target }
type Abstract interface { String() string }
'''
METADATA = '''package peripheral
type Buffer struct{}
func (b *Buffer) String() string { return "outside" }
'''


def source(path, text):
    return {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def setup(body, *, parameters='', imports='', function='func probe'):
    sources = {'module': source('/app/go.mod', 'module example.org/project\n'),
               'target': source('/app/target.go', TARGET),
               'foreign': source('/app/foreign.go', FOREIGN)}
    text = f'package p\n{imports}\n{function}({parameters}) {{ {body} }}\n'
    program = {'id': hashlib.sha256(text.encode()).hexdigest(), 'name': 'probe',
               'path': '/app/probe_test.go', 'text': text, 'source': 'program',
               'sha256': hashlib.sha256(text.encode()).hexdigest()}
    sources['program'] = source(program['path'], text)
    projection = project_material_ports([program], [program_profile(program)],
                                         public_guidance('Support `String`.', ''))
    patch = ('diff --git a/target.go b/target.go\nnew file mode 100644\n'
             '--- /dev/null\n+++ b/target.go\n@@ -0,0 +1,3 @@\n'
             + ''.join('+' + line + '\n' for line in TARGET.splitlines()))
    submitted = {entry['path']: entry['sha256'] for entry in sources.values()}
    metadata = [{**source('/goroot/src/example.net/peripheral/buffer.go', METADATA),
                 'import_path': 'example.net/peripheral', 'image_id': 'frozen-image'}]
    return [program], projection, sources, submitted, patch, metadata


def adapt(inputs, *, metadata=True):
    programs, projection, sources, submitted, patch, api_metadata = inputs
    return bind_public_method_identities(programs, projection, 'Support `String`.',
        patch, sources, submitted, api_metadata=api_metadata if metadata else ())


def test_external_direct_method_needs_declaration_metadata_and_keeps_material():
    inputs = setup('b := new(ext.Buffer); _ = b.String()',
                   imports='import ext "example.net/peripheral"')
    before = repr(inputs[0]), repr(inputs[1])
    unknown = adapt(inputs, metadata=False)
    assert 'String' in unknown['programs'][0]['String'][0]['targets']
    result = adapt(inputs)
    assert 'String' not in result['programs'][0]['String'][0]['targets']
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['owner'] == 'Buffer'
    assert record['declaration']['source'].startswith('api_metadata:')
    assert (repr(inputs[0]), repr(inputs[1])) == before
    assert len(result['programs']) == 1
    assert result['programs'][0]['String'][0]['ports'] == inputs[1]['programs'][0]['String'][0]['ports']


def test_local_direct_method_is_distinct_but_alias_promotion_and_interface_stay_unknown():
    inputs = setup('_ = t.String(); _ = o.String(); _ = a.String(); _ = w.String(); _ = x.String()',
                   parameters='t *Target, o *Other, a *Alias, w *Wrapper, x Abstract')
    result = adapt(inputs)
    records = result['public_method_identity']['occurrences']
    by_call = {inputs[0][0]['text'][a:b]: r['status'] for r in records for a,b in [r['range']]}
    assert by_call == {'t.String()': 'match', 'o.String()': 'foreign',
                       'a.String()': 'unknown', 'w.String()': 'unknown', 'x.String()': 'unknown'}
    assert any(r['reason'] == 'type_alias_owner_unresolved'
               for r in result['public_method_identity']['issues'])


def test_shadowed_new_and_competing_writes_do_not_prove_a_receiver():
    inputs = setup('new := func(int) *Other { return nil }; b := new(1); _ = b.String(); '
                   'v := &Other{}; v = &Other{}; _ = v.String()')
    result = adapt(inputs)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(r['status'] == 'unknown' for r in result['public_method_identity']['occurrences'])


def test_provider_credit_is_trimmed_by_target_profile_and_call_range():
    inputs = setup('_ = t.String(); _ = o.String()', parameters='t *Target, o *Other')
    projection = inputs[1]
    good, = projection['programs'][0]['String']
    # The real profiler merges these two typed receivers into one profile.
    # Keep that profile and check exact occurrence ownership within it.
    good_span, bad_span = sorted(good['receipt']['operation_ranges'])
    binding = {'root_port': 'receiver', 'source_api': 'Build', 'target': 'String',
               'target_profile': good['profile'], 'target_ranges': (good_span, bad_span),
               'provider_ranges': (('Build', 0, 1),), 'basis': 'target_input_recipe'}
    projection['programs'][0]['Build'] = [{'api': 'Build', 'profile': 0, 'targets': ('String',),
        'ports': (), 'target_bindings': {'String': [binding]},
        'receipt': {'operation_ranges': ((0, 1),), 'target_port_bindings': [binding]}}]
    result = adapt(inputs)
    assert 'String' in result['programs'][0]['String'][0]['targets']
    retained, = result['programs'][0]['Build'][0]['target_bindings']['String']
    assert retained['target_ranges'] == (good_span,)
    projection['programs'][0]['Build'][0]['target_bindings']['String'][0]['target_ranges'] = (bad_span,)
    result = adapt(inputs)
    assert result['programs'][0]['Build'][0]['targets'] == ()
    assert result['programs'][0]['Build'][0]['target_bindings'] == {}


def test_missing_exact_target_postimage_retains_credit():
    inputs = setup('_ = o.String()', parameters='o *Other')
    inputs[3]['/app/target.go'] = 'different-submitted-version'
    result = adapt(inputs)
    assert result['public_method_identity']['removed_roots'] == []
    assert 'String' in result['programs'][0]['String'][0]['targets']
    assert any(r['reason'] == 'patch_method_postimage_unresolved'
               for r in result['public_method_identity']['issues'])


def capture(inputs, key, path, text):
    entry = source(path, text)
    inputs[2][key] = entry
    inputs[3][path] = entry['sha256']
    return entry


def test_submitted_sibling_test_helper_signature_identifies_receiver_without_material_changes():
    inputs = setup('value := makeOther(); _ = value.String()')
    capture(inputs, 'helper', '/app/helpers_test.go',
            'package p\nfunc makeOther() *Other { panic("body is not evaluated") }\n')
    before = repr(inputs[0]), repr(inputs[1])
    result = adapt(inputs, metadata=False)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['owner'] == 'Other'
    assert any(step['basis'] == 'submitted_test_callable_declaration' and step['name'] == 'makeOther'
               for step in record['trace'])
    assert (repr(inputs[0]), repr(inputs[1])) == before
    assert result['public_method_identity']['api_metadata_sources'] == []


def test_submitted_test_type_and_direct_method_are_identity_metadata_only():
    inputs = setup('value := &TestOther{}; _ = value.String()')
    capture(inputs, 'helper', '/app/helpers_test.go',
            'package p\ntype TestOther struct{}\nfunc (v *TestOther) String() string { return "x" }\n')
    result = adapt(inputs, metadata=False)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['path'] == '/app/helpers_test.go'
    assert record['declaration']['owner'] == 'TestOther'
    assert len(result['programs']) == len(inputs[0]) == 1
    assert dict(result['programs'][0]['String'][0]['ports']) == dict(inputs[1]['programs'][0]['String'][0]['ports'])


def test_type_assertion_binds_explicit_local_receiver_type_without_claiming_success():
    inputs = setup('_ = value.(*Target).String(); _ = value.(*Other).String()', parameters='value any')
    result = adapt(inputs, metadata=False)
    records = result['public_method_identity']['occurrences']
    by_call = {inputs[0][0]['text'][a:b]: r for r in records for a, b in [r['range']]}
    assert by_call['value.(*Target).String()']['status'] == 'match'
    foreign = by_call['value.(*Other).String()']
    assert foreign['status'] == 'foreign'
    assertion, = [step for step in foreign['trace'] if step['basis'] == 'explicit_type_assertion_result_type']
    assert assertion['asserted_type'] == '*Other'
    assert assertion['output'] == 0
    a, b = assertion['range']
    assert inputs[0][0]['text'][a:b] == 'value.(*Other)'


def test_qualified_type_assertion_needs_exact_imported_declaration_metadata():
    inputs = setup('_ = value.(*ext.Buffer).String()', parameters='value any',
                   imports='import ext "example.net/peripheral"')
    before = repr(inputs[0]), repr(inputs[1])
    unknown = adapt(inputs, metadata=False)
    assert unknown['public_method_identity']['removed_roots'] == []
    assert unknown['public_method_identity']['occurrences'][0]['status'] == 'unknown'
    result = adapt(inputs)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['source'].startswith('api_metadata:')
    assert any(step['basis'] == 'explicit_type_assertion_result_type' for step in record['trace'])
    assert (repr(inputs[0]), repr(inputs[1])) == before


def test_type_assertion_result_type_follows_explicit_method_return_chain():
    inputs = setup('_ = value.(*ext.Box).Buffer().String()', parameters='value any',
                   imports='import ext "example.net/peripheral"')
    inputs[5].append({**source('/goroot/src/example.net/peripheral/box.go',
        'package peripheral\ntype Box struct{}\nfunc (b *Box) Buffer() *Buffer { return nil }\n'),
        'import_path': 'example.net/peripheral', 'image_id': 'frozen-image'})
    result = adapt(inputs)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['owner'] == 'Buffer'
    assert any(step.get('asserted_type') == '*ext.Box' for step in record['trace'])


def test_comma_ok_type_assertion_does_not_lend_receiver_type_to_boolean_output():
    inputs = setup('typed, ok := value.(*Other); _ = typed.String(); _ = ok', parameters='value any')
    result = adapt(inputs, metadata=False)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    index = _MethodIndex(inputs[2], inputs[3], ())
    parsed = index.file('program')
    ok_read = max((node for node in _nodes(parsed.root)
                   if node.type == 'identifier' and parsed.text(node) == 'ok'), key=lambda node: node.start_byte)
    assert index.receiver(parsed, ok_read) is None


def test_asserted_alias_types_and_interface_dispatch_remain_unknown():
    inputs = setup('_ = value.(*Alias).String(); _ = value.(Abstract).String(); '
                   '_ = value.(*ext.Alias).String()', parameters='value any',
                   imports='import ext "example.net/peripheral"')
    inputs[5].append({**source('/goroot/src/example.net/peripheral/alias.go',
        'package peripheral\ntype Alias = Buffer\n'),
        'import_path': 'example.net/peripheral', 'image_id': 'frozen-image'})
    result = adapt(inputs)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(record['status'] == 'unknown' for record in result['public_method_identity']['occurrences'])
    assert any(issue['reason'] == 'type_alias_owner_unresolved'
               for issue in result['public_method_identity']['issues'])


@pytest.mark.parametrize('body', [
    'type Other = Target; _ = value.(*Other).String()',
    'type Other Target; _ = value.(*Other).String()',
    'type Other = Target; typed, ok := value.(*Other); _ = ok; _ = typed.String()',
    'type Other = Target; typed := new(Other); _ = typed.String()',
    'type Other = Target; typed := &Other{}; _ = typed.String()',
    'type Other = Target; var typed *Other; _ = typed.String()',
    'type Other = Target; use := func(typed *Other) { _ = typed.String() }; _ = use',
])
def test_local_type_declarations_do_not_borrow_package_type_identity(body):
    result = adapt(setup(body, parameters='value any'), metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(record['status'] == 'unknown' for record in result['public_method_identity']['occurrences'])
    assert any(issue['reason'] == 'lexical_type_name_shadowed'
               for issue in result['public_method_identity']['issues'])


@pytest.mark.parametrize('function,imports', [
    ('func probe[Other interface { String() string }]', ''),
    ('func (box Box[Other]) probe', 'type Box[T any] struct{}'),
    ('func (box *Box[Other]) probe', 'type Box[T any] struct{}'),
])
def test_function_and_receiver_type_parameters_do_not_borrow_package_identity(function, imports):
    result = adapt(setup('_ = value.(Other).String()', parameters='value any',
                         function=function, imports=imports), metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(record['status'] == 'unknown' for record in result['public_method_identity']['occurrences'])


def test_generic_helper_result_type_remains_in_its_declaration_scope():
    inputs = setup('_ = identity(t).String()', parameters='t *Target',
        imports='func identity[Other interface { String() string }](value Other) Other { return value }')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert result['public_method_identity']['occurrences'][0]['status'] == 'unknown'
    issue, = [issue for issue in result['public_method_identity']['issues']
               if issue['reason'] == 'lexical_type_name_shadowed']
    a, b = issue['range']
    assert inputs[0][0]['text'][a:b] == 'Other'
    assert b < inputs[0][0]['text'].index('func probe')


@pytest.mark.parametrize('body,parameters', [
    ('var typed *Other; { type Other = Target; _ = typed.String() }', ''),
    ('type Other = Target; _ = typed.String()', 'typed *Other'),
    ('_ = value.(*Other).String(); type Other = Target', 'value any'),
    ('{ type Other = Target }; _ = value.(*Other).String()', 'value any'),
])
def test_type_identity_uses_declaration_position_and_lexical_scope(body, parameters):
    result = adapt(setup(body, parameters=parameters), metadata=False)
    assert result['public_method_identity']['occurrences'][0]['status'] == 'foreign'


@pytest.mark.parametrize('binding,expression', [
    ('type ext = Target', 'value.(*ext.Buffer)'),
    ('ext := 1', 'value.(*ext.Buffer)'),
    ('var ext int', 'new(ext.Buffer)'),
    ('const ext = 1', '&ext.Buffer{}'),
])
def test_local_binding_of_import_name_blocks_qualified_type_identity(binding, expression):
    inputs = setup(f'{binding}; _ = {expression}.String()', parameters='value any',
                   imports='import ext "example.net/peripheral"')
    result = adapt(inputs)
    assert result['public_method_identity']['removed_roots'] == []
    assert result['public_method_identity']['occurrences'][0]['status'] == 'unknown'
    assert any(issue['reason'] == 'lexical_type_name_shadowed' and issue['name'] == 'ext'
               for issue in result['public_method_identity']['issues'])


def test_later_import_shadow_does_not_change_declared_variable_or_function_result_type():
    inputs = setup('var before *ext.Buffer; ext := 1; _ = ext; '
                   '_ = before.String(); _ = makeBuffer().String()',
                   imports='import ext "example.net/peripheral"\n'
                           'func makeBuffer() *ext.Buffer { return nil }')
    result = adapt(inputs)
    assert len(result['public_method_identity']['occurrences']) == 2
    assert all(record['status'] == 'foreign' for record in result['public_method_identity']['occurrences'])


def test_field_type_is_resolved_at_field_declaration_not_receiver_use():
    inputs = setup('type Other = Target; _ = box.Value.String()', parameters='box *Box',
                   imports='type Box struct { Value *Other }')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['occurrences'][0]['status'] == 'foreign'


def test_external_test_package_does_not_lend_same_spelled_helper():
    inputs = setup('value := makeOther(); _ = value.String()')
    capture(inputs, 'helper', '/app/helpers_test.go',
            'package p_test\ntype Other struct{}\nfunc (v *Other) String() string { return "x" }\n'
            'func makeOther() *Other { return nil }\n')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])


def test_imported_package_test_helpers_are_not_visible_to_the_current_test_package():
    inputs = setup('value := dep.MakeOther(); _ = value.String()',
                   imports='import dep "example.org/project/dep"')
    capture(inputs, 'dep', '/app/dep/dep.go',
            'package dep\ntype Other struct{}\nfunc (v *Other) String() string { return "x" }\n')
    capture(inputs, 'helper', '/app/dep/helpers_test.go',
            'package dep\nfunc MakeOther() *Other { return nil }\n')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])


def test_imported_package_without_the_required_type_declaration_stays_unknown():
    inputs = setup('_ = value.String()', parameters='value *dep.Missing',
                   imports='import dep "example.org/project/dep"')
    capture(inputs, 'dep', '/app/dep/dep.go', 'package dep\ntype Other struct{}\n')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])


def test_historical_test_declaration_source_cannot_supply_current_identity():
    inputs = setup('value := makeOther(); _ = value.String()')
    capture(inputs, 'helper', '/app/helpers_test.go', 'package p\nfunc makeOther() *Other { return nil }\n')
    inputs[3]['/app/helpers_test.go'] = hashlib.sha256(b'new submitted helper version').hexdigest()
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])


def test_distinct_conflicting_test_declarations_and_production_conflicts_stay_unknown():
    for suffix in ('_test.go', '.go'):
        inputs = setup('value := makeOther(); _ = value.String()')
        capture(inputs, 'one', '/app/one_test.go', 'package p\nfunc makeOther() *Other { return nil }\n')
        capture(inputs, 'two', '/app/two' + suffix, 'package p\nfunc makeOther() *Target { return nil }\n')
        result = adapt(inputs, metadata=False)
        assert result['public_method_identity']['removed_roots'] == []
        assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])
        assert any(row['reason'] == 'ambiguous_named_declaration' and row['name'] == 'makeOther'
                   for row in result['public_method_identity']['issues'])


def test_duplicate_captures_of_the_same_test_source_are_one_declaration():
    inputs = setup('value := makeOther(); _ = value.String()')
    entry = capture(inputs, 'one', '/app/helpers_test.go', 'package p\nfunc makeOther() *Other { return nil }\n')
    inputs[2]['duplicate_capture'] = dict(entry)
    result = adapt(inputs, metadata=False)
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert len([row for row in result['public_method_identity']['test_declaration_sources']
                if row['path'] == '/app/helpers_test.go']) == 1


def test_no_result_test_callable_keeps_production_name_conflict_unknown():
    inputs = setup('value := makeOther(); _ = value.String()')
    capture(inputs, 'test', '/app/helpers_test.go', 'package p\nfunc makeOther() {}\n')
    capture(inputs, 'production', '/app/helpers.go', 'package p\nfunc makeOther() *Other { return nil }\n')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])
    assert any(row['reason'] == 'ambiguous_named_declaration' and row['name'] == 'makeOther'
               for row in result['public_method_identity']['issues'])


def test_test_alias_interface_and_promotion_are_still_unknown():
    inputs = setup('_ = a.String(); _ = x.String(); _ = w.String()',
                   parameters='a *TestAlias, x TestInterface, w *TestWrapper')
    capture(inputs, 'helper', '/app/helpers_test.go', 'package p\ntype TestAlias = Other\n'
            'type TestInterface interface { String() string }\ntype TestWrapper struct { Other }\n')
    result = adapt(inputs, metadata=False)
    assert result['public_method_identity']['removed_roots'] == []
    assert all(row['status'] == 'unknown' for row in result['public_method_identity']['occurrences'])
    assert any(row['reason'] == 'type_alias_owner_unresolved'
               for row in result['public_method_identity']['issues'])


def test_two_materials_do_not_share_test_scope_and_order_does_not_change_identity():
    inputs = setup('value := makeOther(); _ = value.String()')
    capture(inputs, 'helper', '/app/helpers_test.go', 'package p\nfunc makeOther() *Other { return nil }\n')
    current = inputs[0][0]
    old_text = current['text'] + '// earlier captured file version\n'
    old_source = source(current['path'], old_text)
    inputs[2]['old_program'] = old_source
    old = {**current, 'id': old_source['sha256'], 'text': old_text,
           'source': 'old_program', 'sha256': old_source['sha256']}
    outcomes = []
    for programs in ([current, old], [old, current]):
        projection = project_material_ports(programs, [program_profile(p) for p in programs],
                                             public_guidance('Support `String`.', ''))
        result = bind_public_method_identities(programs, projection, 'Support `String`.',
            inputs[4], inputs[2], inputs[3])
        outcomes.append({row['program']: row['status'] for row in result['public_method_identity']['occurrences']})
    assert outcomes[0] == outcomes[1] == {current['id']: 'foreign', old['id']: 'unknown'}


def close_material(path, text, declarations):
    target = 'package pebble\ntype DB struct{}\nfunc (d *DB) Close() error { return nil }\n'
    sources = {'module': source('/app/go.mod', 'module example.org/project\n'),
               'target': source('/app/db.go', target), 'program': source(path, text), **declarations}
    program = {'id': sources['program']['sha256'], 'name': 'probe', 'path': path, 'text': text,
               'source': 'program', 'sha256': sources['program']['sha256'], 'parts': []}
    projection = project_material_ports([program], [program_profile(program)], public_guidance('Support `Close`.', ''))
    patch = ('diff --git a/db.go b/db.go\nnew file mode 100644\n--- /dev/null\n+++ b/db.go\n'
             '@@ -0,0 +1,3 @@\n' + ''.join('+' + line + '\n' for line in target.splitlines()))
    return bind_public_method_identities([program], projection, 'Support `Close`.', patch, sources,
        {entry['path']: entry['sha256'] for entry in sources.values()})


def test_newreader_explicit_return_type_from_sibling_test_file_identifies_reader_close():
    result = close_material('/app/sstable/table_test.go',
        'package sstable\nfunc probe(){ r,err:=newReader(nil,ReaderOptions{}); _=err; _=r.Close() }\n', {
        'reader': source('/app/sstable/reader.go', 'package sstable\ntype Reader struct{}\n'
                         'type ReaderOptions struct{}\nfunc (r *Reader) Close() error { return nil }\n'),
        'helper': source('/app/sstable/reader_test.go',
            'package sstable\nfunc newReader(r any, o ReaderOptions) (*Reader,error) { return nil,nil }\n')})
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['owner'] == 'Reader'
    assert any(step['basis'] == 'submitted_test_callable_declaration' and step['name'] == 'newReader'
               for step in record['trace'])


def test_filecachetest_explicit_field_type_identifies_production_handle_close():
    result = close_material('/app/use_test.go',
        'package pebble\nfunc probe(){ fct:=newFileCacheTest(); _=fct.blockCacheHandle.Close() }\n', {
        'cache': source('/app/cache/cache.go', 'package cache\ntype Handle struct{}\n'
                        'func (h *Handle) Close() error { return nil }\n'),
        'helper': source('/app/file_cache_test.go', 'package pebble\nimport "example.org/project/cache"\n'
            'type fileCacheTest struct { blockCacheHandle *cache.Handle }\n'
            'func newFileCacheTest() *fileCacheTest { return nil }\n')})
    record, = result['public_method_identity']['occurrences']
    assert record['status'] == 'foreign'
    assert record['declaration']['owner'] == 'Handle'
    assert any(step['basis'] == 'submitted_test_type_declaration' and step['name'] == 'fileCacheTest'
               for step in record['trace'])
