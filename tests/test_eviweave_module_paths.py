"""Indexed module lookup preserves paths and every contextual source version."""
import hashlib

from eviweave.blobs import BlobStore
from eviweave.slicing import ContextProgram, source_role


def program(tmp_path, rows):
    store = BlobStore(tmp_path / 'blobs')
    store.create()
    materials, paths = {}, {}
    for identity, path, text in rows:
        digest = store.put(text.encode())
        materials[identity] = {'path': path, 'sha256': digest}
        paths.setdefault(path, []).append(identity)
    context = {'execution': None, 'source_versions': paths, 'input_versions': {},
               'source_basis': {m: 'snapshot' for m in materials},
               'unresolved_versions': {}, 'unresolved_bytecode_sources': []}
    return ContextProgram(materials, context, {}, lambda info: (store.read(info['sha256']), None))


def test_relative_lookup_keeps_multiple_versions_and_does_not_take_other_directory(tmp_path):
    p = program(tmp_path, [('root', '/app/pkg/api.py', 'from . import helpers\n'),
                           ('old', '/app/pkg/helpers.py', 'VALUE=1\n'),
                           ('new', '/app/pkg/helpers.py', 'VALUE=2\n'),
                           ('elsewhere', '/tmp/helpers.py', 'VALUE=3\n')])
    assert p.module_paths('root', 'helpers', 1) == ['new', 'old']
    assert p.module_paths('root', 'helpers') == ['elsewhere', 'new', 'old']
    assert p.module_paths('root', 'missing') == []


def test_package_and_js_relative_paths_keep_exact_lookup_semantics(tmp_path):
    p = program(tmp_path, [('py', '/app/main.py', 'import pkg\n'),
                           ('package', '/app/pkg/__init__.py', 'VALUE=1\n'),
                           ('js', '/app/ui/main.ts', 'import {run} from "../shared/tool";\n'),
                           ('tool', '/app/shared/tool.ts', 'export function run(){}\n'),
                           ('other', '/other/shared/tool.ts', 'export function run(){}\n')])
    assert p.module_paths('py', 'pkg') == ['package']
    assert p.module_paths('js', '../shared/tool') == ['tool']
    assert p.module_paths('js', 'shared/tool') == ['other', 'tool']


def test_lookup_cache_belongs_to_the_historical_program_context(tmp_path):
    a = program(tmp_path / 'a', [('root', '/app/api.py', ''), ('old', '/app/lib.py', 'VALUE=1\n')])
    b = program(tmp_path / 'b', [('root', '/app/api.py', ''), ('new', '/app/lib.py', 'VALUE=2\n')])
    assert a.module_paths('root', 'lib') == ['old']
    assert b.module_paths('root', 'lib') == ['new']
    assert a.module_paths('root', 'lib') == ['old']


def test_source_inspection_is_not_a_program_execution():
    assert source_role('/app/api.py', {'argv': ['rg', 'def', '/app/api.py']}) == 'source_input'
    assert source_role('/app/api.py', {'argv': ['git', 'diff', '--', '/app/api.py']}) == 'source_input'


def test_go_call_resolution_keeps_package_versions_and_directories_separate(tmp_path):
    p = program(tmp_path, [
        ('root', '/app/pkg/root.go', '''package pkg
func Root() {
    local()
    ambiguous()
}
'''),
        ('local', '/app/pkg/local.go', 'package pkg\nfunc local() {}\n'),
        ('old', '/app/pkg/history.go', 'package pkg\nfunc ambiguous() { println(1) }\n'),
        ('new', '/app/pkg/history.go', 'package pkg\nfunc ambiguous() { println(2) }\n'),
        ('different', '/elsewhere/pkg/local.go', 'package pkg\nfunc local() {}\n'),
    ])
    graph = p.load('root')
    targets = {}
    for node in graph.nodes:
        resolved = p.resolve('root', node['id'])
        for name, _, _ in node['calls']:
            targets[name] = {material for material, _ in resolved}
            if name == 'local':
                assert not p.version_alternatives
                assert 'source_version_not_bound:/app/pkg/history.go' not in p.unresolved
    assert targets['local'] == {'local'}
    assert targets['ambiguous'] == set()
    assert {material for alternatives in p.version_alternatives.values()
            for material, _ in alternatives} == {'old', 'new'}
    assert 'source_version_not_bound:/app/pkg/history.go' in p.unresolved


def test_go_symbol_lookup_keeps_same_sha_occurrences_and_unparsed_siblings(tmp_path):
    p = program(tmp_path, [
        ('root', '/app/pkg/root.go', 'package pkg\nfunc Root() { helper(); absent() }\n'),
        ('first', '/app/pkg/helper.go', 'package pkg\nfunc helper() {}\n'),
        ('second', '/app/pkg/helper.go', 'package pkg\nfunc helper() {}\n'),
        ('broken', '/app/pkg/broken.go', 'package pkg\nfunc broken( {\n'),
        ('other', '/elsewhere/broken.go', 'package pkg\nfunc broken( {\n'),
    ])
    graph = p.load('root')
    targets = {}
    for node in graph.nodes:
        resolved = p.resolve('root', node['id'])
        for name, _, _ in node['calls']:
            targets[name] = {material for material, _ in resolved}
    assert targets['helper'] == {'first', 'second'}
    assert targets['absent'] == set()
    assert not p.version_alternatives
    issues = p.load('broken').issues
    assert issues
    for issue in issues:
        assert issue['kind'] + ':/app/pkg/broken.go' in p.unresolved
        assert issue['kind'] + ':/elsewhere/broken.go' not in p.unresolved
