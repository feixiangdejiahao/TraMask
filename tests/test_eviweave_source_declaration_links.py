import hashlib

import pytest

from eviweave.source_declaration_links import recover_declaration_donors


def inputs(extra=None, test_body='Build(nil).Attach()'):
    texts = {
        'unit': ('/app/internal/widget/widget.go', '''package widget
type Widget struct{}
func Build(x interface{}) *Widget { return &Widget{} }
func (w *Widget) Attach() {}
'''),
        'other': ('/app/internal/other/other.go', '''package other
type Widget struct{}
func Build(x interface{}) *Widget { return &Widget{} }
func (w *Widget) Attach() {}
'''),
        'caller': ('/app/internal/boot/routes.go', '''package boot
import w "example.org/project/internal/widget"
func Routes(s *Services) { helper(); w.Build(s.Value).Attach() }
'''),
        'types': ('/app/internal/boot/state.go', '''package boot
const marker = 4
type Services struct { Value interface{} }
func helper() { _ = marker }
func initializeServices() *Services { return &Services{} }
func unrelated() {}
'''),
        'other_caller': ('/app/internal/unrelated/routes.go', '''package unrelated
import w "example.org/project/internal/other"
func Routes() { w.Build(nil).Attach() }
'''),
        'test': ('/app/internal/widget/widget_test.go', 'package widget\nfunc TestProbe() { ' + test_body + ' }\n'),
    }
    texts.update(extra or {})
    sources = {sid: {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for sid, (path, text) in texts.items()}
    submitted = {entry['path']: entry['sha256'] for entry in sources.values()}
    test = sources['test']
    program = {'id': 'A', 'source': 'test', 'path': test['path'], 'ranges': [[0, len(test['text'].encode())]]}
    return sources, submitted, [program]


def selected_text(program, sources):
    parts = [{'source': program['source'], 'ranges': program['ranges']}] + program['parts']
    return '\n'.join(sources[p['source']]['text'].encode()[a:b].decode() for p in parts for a,b in p['ranges'])


def test_called_definitions_retain_exact_receiver_and_closed_utf8_call_positions():
    sources, submitted, programs = inputs(test_body='Build(nil).Attach()')
    text = 'package widget\n// 说明 retained\n\n// omitted\nfunc TestProbe() { Build(nil).Attach() }\n'
    sources['test']['text'] = text
    sources['test']['sha256'] = hashlib.sha256(text.encode()).hexdigest()
    raw = text.encode()
    spans = [[0, raw.index(b'\n\n')], [raw.index(b'func TestProbe'), len(raw)]]
    programs[0]['ranges'] = spans
    result = recover_declaration_donors(programs, sources, submitted, include_called_definitions=True)
    definitions = [row for row in result['connections'] if row['kind'] == 'imported_operation_definition']
    assert len(definitions) == 2
    donors = {p['id']: p for p in result['programs']}
    assert {donors[row['B']]['name'] for row in definitions} == {'Build', 'Attach'}
    closed = b'\n'.join(raw[start:stop] for start, stop in spans)
    for row in definitions:
        receipt, = row['source_receipts']
        assert closed[slice(*row['call_range'])] == raw[slice(*receipt['A_call']['range'])]
        assert receipt['definition']['source'] == 'unit'
        assert receipt['definition']['owner'] in {'', 'Widget'}
    ancestors = [row for row in result['connections'] if row['kind'] == 'shared_definition_caller_path']
    assert {donors[row['B']]['name'] for row in ancestors} == {'Routes'}
    assert {p['name'] for p in recover_declaration_donors(programs, sources, submitted)['programs']} == {'Routes'}


def test_called_definition_uses_submitted_source_and_preserves_its_build_gate():
    sources, submitted, programs = inputs()
    old = dict(sources['unit'])
    text = '//go:build feature\n// +build feature\n\n' + old['text']
    sources['current'] = {**old, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
    submitted[old['path']] = sources['current']['sha256']
    result = recover_declaration_donors(programs, sources, submitted, include_called_definitions=True)
    donors = {p['id']: p for p in result['programs']}
    for row in result['connections']:
        if row['kind'] == 'imported_operation_definition':
            assert row['source_receipts'][0]['definition']['source'] == 'current'
            assert selected_text(donors[row['B']], sources).startswith(
                '//go:build feature\n// +build feature\n\npackage widget')


def test_called_definition_does_not_guess_a_shadowed_or_ambiguous_call():
    sources, submitted, programs = inputs(test_body='Build := func(interface{}) int { return 1 }; _ = Build(nil)')
    assert recover_declaration_donors(programs, sources, submitted,
                                     include_called_definitions=True)['connections'] == []
    sources, submitted, programs = inputs({'duplicate': ('/vendor/internal/widget/widget.go', '''package widget
type Widget struct{}
func Build(x interface{}) *Widget { return &Widget{} }
func (w *Widget) Attach() {}
''')})
    # Same-package test calls remain unambiguous: the different directory owns
    # another package identity and must not become a direct donor by spelling.
    result = recover_declaration_donors(programs, sources, submitted, include_called_definitions=True)
    assert all(row['source_receipts'][0]['definition']['source'] == 'unit'
               for row in result['connections'] if row['kind'] == 'imported_operation_definition')


def test_missing_package_in_negative_go_fixture_is_preserved_as_unresolved():
    sources, submitted, programs = inputs(extra={
        'bad': ('/app/_test/bad0.go', 'println("Hello")\n\n// Error: expected package\n')})
    result = recover_declaration_donors(programs, sources, submitted)
    assert [p['name'] for p in result['programs']] == ['Routes']
    assert {'reason': 'source_package_clause_missing', 'source': 'bad',
            'path': sources['bad']['path'], 'sha256': sources['bad']['sha256']} in result['unresolved']


def test_shared_declaration_uses_package_and_receiver_not_method_spelling():
    sources, submitted, programs = inputs()
    result = recover_declaration_donors(programs, sources, submitted)
    donor, = result['programs']
    assert donor['name'] == 'Routes' and donor['source'] == 'caller'
    connection, = result['connections']
    assert connection['A'] == 'A'
    definitions = connection['source_receipts']
    assert {row['shared_definition']['name'] for row in definitions} == {'Build', 'Attach'}
    assert {row['shared_definition']['owner'] for row in definitions} == {'', 'Widget'}
    assert all(row['shared_definition']['source'] == 'unit' for row in definitions)
    assert all(row['import_binding'][0]['basis'] == 'unique_multicomponent_import_directory_suffix' for row in definitions)
    for row in definitions:
        for key in ['A_call', 'B_call', 'shared_definition']:
            ref = row[key]
            assert sources[ref['source']]['text'].encode()[slice(*ref['range'])]


def test_closure_follows_referenced_same_package_declarations_without_unrelated_constructor():
    sources, submitted, programs = inputs()
    donor, = recover_declaration_donors(programs, sources, submitted)['programs']
    text = selected_text(donor, sources)
    assert 'type Services struct' in text and 'func helper()' in text and 'const marker = 4' in text
    assert 'initializeServices' not in text and 'unrelated()' not in text
    assert donor['support_sources'] == ['caller', 'types']
    assert donor['closure']['max_depth'] == 2
    assert donor['closure']['declarations'] == 4
    assert donor['closure']['selected_bytes'] == sum(
        b-a for part in [{'source': donor['source'], 'ranges': donor['ranges']}] + donor['parts'] for a,b in part['ranges'])


def test_struct_attachment_keeps_its_original_statement_terminator():
    from eviweave.anchors import _parser

    sources, submitted, programs = inputs()
    sources['caller']['text'] = sources['caller']['text'].replace('helper(); ', '')
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    donor, = recover_declaration_donors(programs, sources, submitted)['programs']
    part, = donor['parts']
    raw = sources[part['source']]['text'].encode()
    fragment = b'\n'.join(raw[a:b] for a, b in part['ranges'])
    assert fragment.endswith(b'type Services struct { Value interface{} }\n')
    assert not _parser('.go').parse(fragment).root_node.has_error
    assert b'initializeServices' not in fragment


def test_shadowed_constructor_or_import_does_not_create_a_production_link():
    for body in ['Build := func(interface{}) int { return 1 }; _ = Build(nil)',
                 'var Build func(interface{}) int; _ = Build(nil)']:
        sources, submitted, programs = inputs(test_body=body)
        assert recover_declaration_donors(programs, sources, submitted)['connections'] == []
    sources, submitted, programs = inputs()
    sources['caller']['text'] = '''package boot
import w "example.org/project/internal/widget"
func Routes() { w := struct{Build func(interface{}) int}{}; _ = w.Build(nil) }
'''
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []


def test_submitted_version_is_required_and_parse_errors_are_reported():
    sources, submitted, programs = inputs({'broken': ('/app/internal/broken/bad.go', 'package broken\nfunc')})
    submitted[sources['caller']['path']] = 'another-submission'
    result = recover_declaration_donors(programs, sources, submitted)
    assert result['programs'] == []
    assert any(row['reason'] == 'source_parse_error' and row['source'] == 'broken' for row in result['unresolved'])


def test_ambiguous_import_suffix_remains_unresolved():
    sources, submitted, programs = inputs({'duplicate': ('/vendor/internal/widget/widget.go', '''package widget
type Widget struct{}
func Build(x interface{}) *Widget { return &Widget{} }
func (w *Widget) Attach() {}
''')})
    result = recover_declaration_donors(programs, sources, submitted)
    assert result['connections'] == []
    assert any(row['reason'] == 'ambiguous_import_directory_suffix' for row in result['unresolved'])


def test_receiver_from_parameter_field_and_named_constructor_result_is_bound():
    sources, submitted, programs = inputs(test_body='var x *Widget; x.Attach()')
    sources['caller']['text'] = '''package boot
import w "example.org/project/internal/widget"
type Container struct { Client *w.Widget }
func Routes(c *Container) { c.Client.Attach() }
'''
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    result = recover_declaration_donors(programs, sources, submitted)
    donor, = result['programs']
    assert 'type Container struct' in selected_text(donor, sources)
    assert result['connections'][0]['source_receipts'][0]['shared_definition']['owner'] == 'Widget'


def test_local_test_helper_is_not_a_production_function_by_name():
    sources, submitted, programs = inputs(test_body='_ = Build(nil)')
    sources['test']['text'] += 'func Build(x interface{}) int { return 0 }\n'
    programs[0]['ranges'] = [[0, len(sources['test']['text'].encode())]]
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []


def test_parent_caller_closure_includes_initialization_only_when_actually_referenced():
    sources, submitted, programs = inputs({'entry': ('/app/internal/boot/entry.go', '''package boot
func Launch() { state := initializeServices(); Routes(state) }
''')})
    result = recover_declaration_donors(programs, sources, submitted)
    launch = next(p for p in result['programs'] if p['name'] == 'Launch')
    routes = next(p for p in result['programs'] if p['name'] == 'Routes')
    assert 'initializeServices' in selected_text(launch, sources)
    assert 'initializeServices' not in selected_text(routes, sources)
    connection = next(c for c in result['connections'] if c['B'] == launch['id'])
    assert all(r['reverse_call_hops'] == 2 for r in connection['source_receipts'])
    for row in connection['source_receipts']:
        assert [edge['caller']['name'] for edge in row['caller_path']] == ['Routes', 'Launch']
        assert row['B_call']['source'] == 'entry'
    assert launch['closure']['max_depth'] == 3


def test_recursive_call_graph_has_finite_shortest_caller_paths():
    sources, submitted, programs = inputs({'entry': ('/app/internal/boot/entry.go', '''package boot
func Launch() { Routes(nil); Other() }
func Other() { Launch() }
''')})
    result = recover_declaration_donors(programs, sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Routes', 'Launch', 'Other'}
    for connection in result['connections']:
        for receipt in connection['source_receipts']:
            path = receipt['caller_path']
            identities = [(x['caller']['source'], tuple(x['caller']['range'])) for x in path]
            assert len(identities) == len(set(identities))


def test_closure_resolves_local_methods_by_receiver_type():
    sources, submitted, programs = inputs({'local': ('/app/internal/boot/local.go', '''package boot
type Used struct{}
type Noise struct{}
func (x *Used) Step() { _ = marker }
func (x *Noise) Step() { panic("unrelated") }
''')})
    sources['caller']['text'] = sources['caller']['text'].replace('helper();', 'var x *Used; x.Step();')
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    donor, = recover_declaration_donors(programs, sources, submitted)['programs']
    text = selected_text(donor, sources)
    assert 'func (x *Used) Step()' in text
    assert 'Noise' not in text and 'unrelated' not in text


def test_binding_names_are_not_references_to_package_declarations():
    sources, submitted, programs = inputs({'names': ('/app/internal/boot/names.go', '''package boot
func ignored() {}
func shadow() {}
''')})
    sources['caller']['text'] = sources['caller']['text'].replace('Routes(s *Services)', 'Routes(s *Services, ignored int)').replace('helper();', 'shadow := 1; _ = shadow;')
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    donor, = recover_declaration_donors(programs, sources, submitted)['programs']
    text = selected_text(donor, sources)
    assert 'func ignored()' not in text and 'func shadow()' not in text


def test_duplicate_import_alias_does_not_choose_the_last_import():
    sources, submitted, programs = inputs()
    sources['caller']['text'] = sources['caller']['text'].replace('import w "example.org/project/internal/widget"',
        'import w "example.org/project/internal/other"\nimport w "example.org/project/internal/widget"')
    sources['caller']['sha256'] = hashlib.sha256(sources['caller']['text'].encode()).hexdigest()
    submitted[sources['caller']['path']] = sources['caller']['sha256']
    result = recover_declaration_donors(programs, sources, submitted)
    assert result['connections'] == []
    assert any(row['reason'] == 'ambiguous_import_alias' for row in result['unresolved'])


def module_inputs(extra=None, imported='"example.org/project/v2/parser"', call='syntax.ParseSrc()'):
    texts = {
        'module': ('/app/go.mod', 'module example.org/project/v2\n\ngo 1.20\n'),
        'parser': ('/app/parser/lexer.go', 'package syntax\nfunc ParseSrc() {}\n'),
        'caller': ('/app/run.go', '''package engine
import p "example.org/project/v2/parser"
func Run() { p.ParseSrc() }
func Boot() { Run() }
'''),
        'test': ('/tmp/probe.go', 'package main\nimport ' + imported + '\nfunc main() { ' + call + ' }\n'),
    }
    texts.update(extra or {})
    sources = {sid: {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for sid, (path, text) in texts.items()}
    submitted = {entry['path']: entry['sha256'] for sid, entry in sources.items() if sid != 'test'}
    source = sources['test']
    program = {'id': 'A', 'source': 'test', 'path': source['path'], 'ranges': [[0, len(source['text'].encode())]]}
    return sources, submitted, [program]


def test_module_identity_binds_single_component_subpackage_and_declared_default_alias():
    sources, submitted, programs = module_inputs({
        'other_module': ('/other/go.mod', 'module example.org/other\n'),
        'other_parser': ('/other/parser/lexer.go', 'package syntax\nfunc ParseSrc() {}\n')})
    result = recover_declaration_donors(programs, sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Run', 'Boot'}
    for connection in result['connections']:
        for receipt in connection['source_receipts']:
            assert receipt['shared_definition']['source'] == 'parser'
            assert receipt['import_binding'][0]['basis'] == 'submitted_go_module_path'
            assert receipt['import_binding'][0]['module']['source'] == 'module'


def test_versioned_root_import_uses_package_clause_instead_of_path_leaf():
    sources, submitted, programs = module_inputs(imported='"example.org/project/v2"', call='engine.Run()')
    result = recover_declaration_donors(programs, sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Boot'}
    receipt = result['connections'][0]['source_receipts'][0]
    assert receipt['shared_definition']['name'] == 'Run'
    assert receipt['import_binding'][0]['source_directory'] == '/app'


@pytest.mark.parametrize('alias,call,connected', [
    ('p', 'p.ParseSrc()', True),
    ('p', 'syntax.ParseSrc()', False),
    ('p', 'p := struct{ParseSrc func()}{}; p.ParseSrc()', False),
    ('_', 'syntax.ParseSrc()', False),
    ('.', 'syntax.ParseSrc()', False),
])
def test_module_binding_preserves_explicit_aliases_and_lexical_shadowing(alias, call, connected):
    sources, submitted, programs = module_inputs(imported=alias + ' "example.org/project/v2/parser"', call=call)
    assert bool(recover_declaration_donors(programs, sources, submitted)['connections']) == connected


def test_module_bound_package_never_matches_another_module_by_suffix():
    sources, submitted, programs = inputs({
        'module': ('/app/go.mod', 'module example.org/unrelated\n')})
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []
    del sources['module']
    # A known submitted go.mod whose body is absent must not enable suffix inference.
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []


def test_nested_module_owns_its_directory_even_with_a_different_module_identity():
    sources, submitted, programs = module_inputs({
        'nested': ('/app/parser/go.mod', 'module example.org/independent\n')})
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []
    for sid in ['test', 'caller']:
        source = sources[sid]
        source['text'] = source['text'].replace('example.org/project/v2/parser', 'example.org/independent')
        source['sha256'] = hashlib.sha256(source['text'].encode()).hexdigest()
        if sid != 'test':
            submitted[source['path']] = source['sha256']
    result = recover_declaration_donors(programs, sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Run', 'Boot'}
    assert result['connections'][0]['source_receipts'][0]['import_binding'][0]['module']['source'] == 'nested'


def test_duplicate_module_roots_are_unresolved_even_when_one_package_is_missing():
    sources, submitted, programs = module_inputs({
        'other_module': ('/other/go.mod', 'module example.org/project/v2\n')})
    result = recover_declaration_donors(programs, sources, submitted)
    assert result['connections'] == []
    assert any(row['reason'] == 'ambiguous_go_module_identity' for row in result['unresolved'])


def test_module_and_dependencies_use_submitted_versions_while_entry_keeps_history():
    sources, submitted, programs = module_inputs({
        'old_module': ('/app/go.mod', 'module example.org/old\n'),
        'new_test': ('/tmp/probe.go', 'package main\nfunc main() {}\n'),
        'old_parser': ('/app/parser/lexer.go', 'package syntax\nfunc Different() {}\n')})
    for sid in ['module', 'parser']:
        submitted[sources[sid]['path']] = sources[sid]['sha256']
    result = recover_declaration_donors(programs, sources, submitted)
    assert {p['name'] for p in result['programs']} == {'Run', 'Boot'}
    for connection in result['connections']:
        for receipt in connection['source_receipts']:
            assert receipt['A_call']['source'] == 'test'
            assert receipt['shared_definition']['source'] == 'parser'
            assert receipt['import_binding'][0]['module']['source'] == 'module'
    submitted[sources['module']['path']] = sources['old_module']['sha256']
    assert recover_declaration_donors(programs, sources, submitted)['connections'] == []


@pytest.mark.parametrize('module_text', ['', 'module first\nmodule second\n', 'module "unterminated\n'])
def test_unparsed_module_metadata_is_recorded_without_suffix_inference(module_text):
    sources, submitted, programs = module_inputs({'module': ('/app/go.mod', module_text)})
    result = recover_declaration_donors(programs, sources, submitted)
    assert result['connections'] == []
    assert any(row['reason'] == 'unresolved_go_module_directive' for row in result['unresolved'])
