import copy
import hashlib
import os
import shutil
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.source_declaration_links import link_go_imported_constants


def inputs(body='_ = dep.First; _ = dep.Second', extra=None, imported='dep "example.org/sample/kinds"'):
    texts = {
        'module': ('/app/go.mod', 'module example.org/sample\n'),
        'test': ('/app/probe_test.go', f'package sample\nimport {imported}\nfunc TestProbe() {{ {body} }}\n'),
        'kinds': ('/app/kinds/kinds.go', '''package actualname
type Kind int
const base = 10
const (
    First Kind = iota + base
    Second
    Third
)
const Unrelated = "do not include"
var Variable = 1
func Function() {}
'''),
        'other': ('/other/go.mod', 'module example.org/other\n'),
        'other_kinds': ('/other/kinds/kinds.go', 'package actualname\nconst First = "wrong module"\n'),
    }
    texts.update(extra or {})
    sources = {sid: {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for sid, (path, text) in texts.items()}
    submitted = {s['path']: s['sha256'] for s in sources.values()}
    source = sources['test']
    program = {'id': 'existing-A', 'source': 'test', 'path': source['path'], 'sha256': source['sha256'],
               'name': 'TestProbe', 'kind': 'formal_test', 'agent_eligible': True,
               'text': source['text'], 'ranges': [[0, len(source['text'].encode())]],
               'body_range': [source['text'].index('func TestProbe'), len(source['text'].encode())-1],
               'parts': [], 'support_sources': ['test']}
    return sources, submitted, [program]


def attachment_text(program, sources):
    return '\n'.join(sources[p['source']]['text'].encode()[a:b].decode()
                     for p in program['parts'] for a, b in p['ranges'])


def test_grouped_const_recovers_exact_lexical_closure_without_independent_program():
    sources, submitted, programs = inputs()
    before = copy.deepcopy(programs)
    result = link_go_imported_constants(programs, sources, submitted)
    updated, = result['programs']
    assert programs == before
    assert {k: v for k, v in updated.items() if k not in {'parts', 'support_sources'}} == {
        k: v for k, v in before[0].items() if k not in {'parts', 'support_sources'}}
    text = attachment_text(updated, sources)
    assert 'Third' in text and 'const base = 10' in text and 'type Kind int' in text
    assert 'Unrelated' not in text and 'wrong module' not in text and 'Function' not in text
    assert not _parser('.go').parse(text.encode()).root_node.has_error
    connection, = result['connections']
    first, second = connection['references']
    assert first['declaration']['range'] == second['declaration']['range']
    assert first['import_binding']['basis'] == 'submitted_go_module_path'
    assert result['index_stats']['const_closures'] == 1
    assert link_go_imported_constants(result['programs'], sources, submitted)['programs'] == result['programs']


@pytest.mark.parametrize('body', [
    'dep := struct{First int}{}; _ = dep.First',
    'var dep struct{First int}; _ = dep.First',
    'func(dep struct{First int}) { _ = dep.First }(struct{First int}{})',
    '_ = dep.Variable; dep.Function()',
])
def test_shadowed_selector_or_nonconstant_does_not_attach(body):
    sources, submitted, programs = inputs(body)
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['programs'] == programs and result['connections'] == []


TYPED_LOCAL_CONST_SOURCE = '''package sample
import dep "example.org/sample/kinds"
type Local int
func (Local) First() {}
var _ = dep.Variable
func TestProbe() { const dep Local = 0; _ = dep.First }
'''


def test_typed_local_const_method_value_is_not_an_imported_constant():
    sources, submitted, programs = inputs(extra={'test': ('/app/probe_test.go', TYPED_LOCAL_CONST_SOURCE)})
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['programs'] == programs and result['connections'] == []


def test_const_initializer_and_after_block_references_keep_import_binding():
    text = TYPED_LOCAL_CONST_SOURCE.replace(
        'const dep Local = 0; _ = dep.First',
        '{ const dep Local = Local(dep.First); _ = dep.First }; _ = dep.Second')
    sources, submitted, programs = inputs(extra={'test': ('/app/probe_test.go', text)})
    result = link_go_imported_constants(programs, sources, submitted)
    connection, = result['connections']
    refs = [r['reference']['range'] for r in connection['references']]
    first = text.index('dep.First')
    second = text.index('dep.Second')
    assert refs == [[first, first+len('dep.First')], [second, second+len('dep.Second')]]


@pytest.mark.skipif(shutil.which('go') is None, reason='Go compiler unavailable')
def test_typed_constant_shadow_fixture_is_valid_go(tmp_path):
    (tmp_path / 'go.mod').write_text('module example.org/sample\n\ngo 1.20\n')
    (tmp_path / 'probe.go').write_text(TYPED_LOCAL_CONST_SOURCE)
    (tmp_path / 'kinds').mkdir()
    (tmp_path / 'kinds/kinds.go').write_text('package kinds\nconst First = 1\nvar Variable = 2\n')
    # Compile the local fixture only. It has no downloaded dependencies and
    # no test entry point or subject-repository execution.
    result = subprocess.run(['go', 'build', './...'], cwd=tmp_path, text=True, capture_output=True,
                            env={**os.environ, 'GOTOOLCHAIN': 'local', 'GOPROXY': 'off',
                                 'GOSUMDB': 'off', 'GOWORK': 'off', 'GO111MODULE': 'on'}, timeout=60)
    assert result.returncode == 0, result.stderr


def test_declared_default_package_name_and_reference_range_are_respected():
    sources, submitted, programs = inputs('_ = actualname.First', imported='"example.org/sample/kinds"')
    original = sources['test']['text']
    sources['test']['text'] += 'func Ignored() { _ = actualname.Unrelated }\n'
    sources['test']['sha256'] = hashlib.sha256(sources['test']['text'].encode()).hexdigest()
    programs[0]['sha256'] = submitted[programs[0]['path']] = sources['test']['sha256']
    assert programs[0]['text'] == original
    result = link_go_imported_constants(programs, sources, submitted)
    text = attachment_text(result['programs'][0], sources)
    assert 'Third' in text and 'Unrelated' not in text


def test_historical_entry_cannot_borrow_submitted_dependency_versions():
    sources, submitted, programs = inputs(extra={
        'new_test': ('/app/probe_test.go', 'package sample\nfunc TestProbe() {}\n'),
        'old_kinds': ('/app/kinds/kinds.go', 'package actualname\nconst First = "old"\n'),
    })
    submitted[sources['kinds']['path']] = sources['kinds']['sha256']
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['programs'] == programs and result['connections'] == []
    assert result['unresolved'][0]['reason'] == 'program_source_not_in_submitted_dependency_view'
    submitted[programs[0]['path']] = programs[0]['sha256']
    result = link_go_imported_constants(programs, sources, submitted)
    assert 'Third' in attachment_text(result['programs'][0], sources)
    assert {p['source'] for p in result['programs'][0]['parts']} == {'kinds'}


def test_existing_parts_are_followed_only_in_their_own_submitted_version():
    sources, submitted, programs = inputs(body='_ = 1', extra={
        'helper': ('/app/helper.go', 'package sample\nimport dep "example.org/sample/kinds"\nfunc helper(){ _ = dep.First }\n'),
    })
    part = {'source': 'helper', 'ranges': [[0, len(sources['helper']['text'].encode())]], 'basis': 'existing'}
    programs[0]['parts'] = [part]
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['programs'][0]['parts'][0] == part
    assert 'Third' in attachment_text(result['programs'][0], sources)
    submitted[sources['helper']['path']] = 'not-this-version'
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['programs'] == programs
    assert result['unresolved'][0]['reason'] == 'attachment_source_not_in_submitted_dependency_view'


def test_referenced_const_import_chain_is_finite_and_keeps_exact_providers():
    sources, submitted, programs = inputs(extra={
        'kinds': ('/app/kinds/kinds.go', 'package actualname\nimport "example.org/sample/seed"\nconst (\n First = seed.Value\n Second = First+1\n)\n'),
        'seed': ('/app/seed/seed.go', 'package seed\nconst Value = 7\nconst Noise = "unused"\n'),
    })
    result = link_go_imported_constants(programs, sources, submitted)
    assert {p['source'] for p in result['programs'][0]['parts']} == {'kinds', 'seed'}
    assert 'Noise' not in attachment_text(result['programs'][0], sources)
    assert result['index_stats']['const_closures'] == 2


@pytest.mark.parametrize('extra,reason', [
    ({'duplicate': ('/app/kinds/duplicate.go', 'package actualname\nconst First = 1\n')}, 'ambiguous_named_declaration'),
    ({'duplicate_module': ('/else/go.mod', 'module example.org/sample\n')}, 'ambiguous_go_module_identity'),
    ({'kinds': ('/app/kinds/kinds.go', 'package actualname\nconst (')}, 'source_parse_error'),
])
def test_ambiguous_or_unparseable_dependencies_remain_explicit(extra, reason):
    sources, submitted, programs = inputs('_ = dep.First', extra=extra)
    result = link_go_imported_constants(programs, sources, submitted)
    assert result['connections'] == [] and result['programs'] == programs
    assert any(row['reason'] == reason for row in result['unresolved'])
