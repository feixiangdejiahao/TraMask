import hashlib
import subprocess
import sys

import pytest

from eviweave.python_source_links import recover_python_declarations, source_callable_paths


def recover(body, files):
    sources = {path: {'path': path, 'text': text,
                      'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for path, text in files.items()}
    submitted = {path: source['sha256'] for path, source in sources.items()}
    result = recover_python_declarations(
        [{'id': 'agent', 'path': '/tmp/probe.py', 'text': body}], sources, submitted)
    for program in result['programs']:
        original = sources[program['source']]['text'].encode()
        assert program['text'] == '\n'.join(original[a:b].decode() for a, b in program['ranges'])
    return result


def test_package_reexport_recovers_constructor_and_same_source_producer():
    files = {
        '/repo/src/library/__init__.py': 'from .objects import *\n',
        '/repo/src/library/objects.py':
        'class Value:\n    def __init__(self, label=None):\n        self.label=label\n'
        'class Parser:\n    def parse(self, text):\n        return Value(text)\n'
        'def unrelated():\n    raise RuntimeError("exclude")\n'}
    result = recover('from library import Parser\np=Parser()\nprint(p.parse("a"))\n', files)
    assert len(result['connections']) == 1
    assert len(result['programs']) == 1
    donor = result['programs'][0]
    assert 'class Parser' in donor['text'] and 'class Value' in donor['text']
    assert 'unrelated' not in donor['text']
    assert [step['name'] for step in result['connections'][0]['resolution']] == ['Parser', 'Parser']


@pytest.mark.parametrize('body,entry,reaches_target,local_hops', [
    ('def connect(value):\n    return public_target(value)\n', 'connect', True, 0),
    ('def connect(value):\n    def helper():\n        return public_target(value)\n'
     '    return helper()\n', 'connect', True, 1),
    ('def connect(value):\n    def unused():\n        return public_target(value)\n'
     '    return value\n', 'connect', False, None),
    ('class Adapter:\n    def __init__(self, value):\n        self.value=value\n'
     '    def unused(self):\n        return public_target(self.value)\n', 'Adapter', False, None),
    ('def connect(value):\n    def unused(result=public_target(value)):\n        return result\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    unused=lambda result=public_target(value): result\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    def identity(_):\n        return lambda function: function\n'
     '    @identity(public_target(value))\n    def unused():\n        return value\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    class Unused(type(public_target(value))):\n        pass\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    class Unused:\n        result=public_target(value)\n'
     '        def method(self):\n            return public_target(value)\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    unused=(public_target(item) for item in [value])\n'
     '    return value\n', 'connect', False, None),
    ('def connect(value):\n    unused=(item for item in [public_target(value)])\n'
     '    return value\n', 'connect', True, 0),
    ('def connect(value):\n    def helper():\n        yield public_target(value)\n'
     '    unused=helper()\n    return value\n', 'connect', False, None),
    ('def connect(value):\n    async def helper():\n        return public_target(value)\n'
     '    pending=helper()\n    pending.close()\n    return value\n', 'connect', False, None),
    ('def connect(value):\n    def suppress(function):\n        return lambda: None\n'
     '    @suppress\n    def helper():\n        return public_target(value)\n'
     '    helper()\n    return value\n', 'connect', False, None),
])
def test_source_transitive_calls_follow_invoked_bodies_not_unused_declarations(
        tmp_path, body, entry, reaches_target, local_hops):
    files = {'/repo/bridge.py': 'from library import public_target\n' + body,
             '/repo/library.py': 'calls=[]\ndef public_target(value):\n    calls.append(value)\n    return value\n'}
    agent = f'from bridge import {entry}\n{entry}(1)\n'
    for path, text in files.items():
        (tmp_path / path.rsplit('/', 1)[-1]).write_text(text)
    executed = subprocess.run([sys.executable, '-c', agent + 'import library\nprint(len(library.calls))\n'],
                              cwd=tmp_path, check=True, capture_output=True, text=True)
    assert int(executed.stdout) == int(reaches_target)
    result = recover(agent, files)
    roots = [program for program in result['programs'] if program['source'] == '/repo/bridge.py']
    assert len(roots) == 1
    target_edges = [edge for edge in result['connections'] if edge['definition_api'] == 'library.public_target']
    assert bool(target_edges) == reaches_target
    checked = source_callable_paths(roots[0])
    assert bool(checked['calls']) == reaches_target
    if reaches_target:
        assert len(target_edges[0]['definition_path'][-1]['local_call_path']) == local_hops
        assert len(checked['calls'][0]['local_call_path']) == local_hops
    elif entry == 'Adapter':
        assert any(row['reason'] == 'class_constructor_transitive_calls_unresolved'
                   for row in checked['unresolved'])
        assert any(row.get('reason') == 'class_constructor_transitive_calls_unresolved'
                   for row in result['unresolved'])


def test_nested_annotations_are_unknown_without_claiming_evaluation(tmp_path):
    files = {'/repo/bridge.py': 'from __future__ import annotations\n'
             'from library import public_target\ndef connect(value):\n'
             '    def unused(result: public_target(value)):\n        return result\n'
             '    return value\n',
             '/repo/library.py': 'calls=[]\ndef public_target(value):\n    calls.append(value)\n    return value\n'}
    body = 'from bridge import connect\nconnect(1)\n'
    for path, text in files.items():
        (tmp_path / path.rsplit('/', 1)[-1]).write_text(text)
    executed = subprocess.run([sys.executable, '-c', body + 'import library\nprint(library.calls)\n'],
                              cwd=tmp_path, check=True, capture_output=True, text=True)
    assert executed.stdout == '[]\n'
    result = recover(body, files)
    assert len(result['connections']) == 1
    assert any(row.get('reason') == 'annotation_evaluation_unresolved' for row in result['unresolved'])


def test_import_alias_and_local_shadow_are_distinct():
    files = {'/repo/library.py': 'def inspect(x):\n    return x\n'}
    body = ('from library import inspect as examine\n'
            'examine(1)\n'
            'def local(examine):\n    examine(2)\n'
            'def local_write():\n    examine(3)\n    examine=lambda x:x\n'
            'examine=lambda x:x\nexamine(4)\n')
    result = recover(body, files)
    assert len(result['connections']) == 1
    start, end = result['connections'][0]['call_range']
    assert body.encode()[start:end] == b'examine(1)'


def test_module_alias_and_explicit_reexport():
    files = {'/repo/lib/__init__.py': 'from .impl import make as build\n',
             '/repo/lib/impl.py': 'def make(x):\n    return x\n'}
    result = recover('import lib as l\nl.build(3)\n', files)
    assert [program['name'] for program in result['programs']] == ['make']


def test_ambiguous_module_is_retained_as_unresolved():
    result = recover('from same import make\nmake(2)\n', {
        '/repo/first/same.py': 'def make(x):\n    return x\n',
        '/repo/second/same.py': 'def make(x):\n    return x+1\n'})
    assert result['connections'] == []
    assert result['unresolved'][0]['kind'] == 'ambiguous_python_module'


def test_submitted_identity_excludes_an_old_definition():
    old = 'def make():\n    return 1\n'
    new = 'def make():\n    return 2\n'
    sources = {sid: {'path': '/repo/lib.py', 'text': text,
                     'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for sid, text in [('old', old), ('new', new)]}
    result = recover_python_declarations([{'id': 'A', 'path': '/tmp/probe.py',
                                          'text': 'from lib import make\nprint(make())\n'}],
                                        sources, {'/repo/lib.py': sources['new']['sha256']})
    assert [program['source'] for program in result['programs']] == ['new']


def test_reexport_cycle_terminates_without_inventing_a_definition():
    result = recover('from lib import missing\nmissing()\n', {
        '/repo/lib/__init__.py': 'from .other import missing\n',
        '/repo/lib/other.py': 'from . import missing\n'})
    assert result['connections'] == []


def test_same_named_reexport_terminates_when_the_submodule_is_missing_from_the_index():
    body = 'from lib import build, ready\nbuild()\nready()\n'
    files = {'/repo/lib/__init__.py': 'from lib.build import build\ndef ready(): return True\n'}
    limited = recover(body, files)
    assert [p['name'] for p in limited['programs']] == ['ready']
    assert [(r['kind'], r['path'], r['name']) for r in limited['unresolved']] == [
        ('python_import_resolution_cycle', '/repo/lib/__init__.py', 'build')]

    files['/repo/lib/build.py'] = 'def build(): return 1\n'
    complete = recover(body, files)
    assert {p['name'] for p in complete['programs']} == {'ready', 'build'}
    assert complete['unresolved'] == []


def test_repeated_module_alias_can_consume_successive_attributes():
    result = recover('import lib\nlib.owner.owner.ready()\n', {
        '/repo/lib.py': 'import lib as owner\ndef ready(): return True\n'})
    assert [p['name'] for p in result['programs']] == ['ready']
    assert result['unresolved'] == []


@pytest.mark.parametrize('body,expected', [
    ('from library import chosen\nprint((lambda chosen: chosen())(lambda: 2))\n', '2\n'),
    ('from library import chosen\nprint([chosen() for chosen in [lambda: 2]])\n', '[2]\n'),
    ('from library import chosen\nprint([(lambda: chosen())() for chosen in [lambda: 2]])\n', '[2]\n'),
    ('from library import chosen\ndef probe():\n    x=chosen()\n    from other import chosen\n'
     'try:\n    probe()\nexcept UnboundLocalError:\n    print("blocked")\n', 'blocked\n'),
    ('from library import *\ntry:\n    hidden()\nexcept NameError:\n    print("hidden")\n', 'hidden\n'),
    ('from library import chosen\nfrom other import *\nprint(chosen())\n', '2\n'),
])
def test_real_scope_and_star_imports_do_not_link_the_wrong_provider(tmp_path, body, expected):
    files = {'library.py': '__all__=["chosen"]\ndef chosen():\n    return 1\ndef hidden():\n    return 3\n',
             'other.py': 'def chosen():\n    return 2\n', 'probe.py': body}
    for filename, content in files.items():
        (tmp_path / filename).write_text(content)
    completed = subprocess.run([sys.executable, str(tmp_path / 'probe.py')], cwd=tmp_path,
                               check=True, capture_output=True, text=True)
    assert completed.stdout == expected
    result = recover(body, {'/repo/' + path: text for path, text in files.items()})
    assert not any(program['source'] == '/repo/library.py' for program in result['programs'])


def test_later_reexport_replaces_earlier_definition(tmp_path):
    files = {'other.py': 'def chosen():\n    return 2\n',
             'bridge.py': 'def chosen():\n    return 1\nfrom other import chosen\n'}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    body = 'from bridge import chosen\nprint(chosen())\n'
    output = subprocess.run([sys.executable, '-c', body], cwd=tmp_path,
                            check=True, capture_output=True, text=True)
    assert output.stdout == '2\n'
    result = recover(body, {'/repo/' + name: text for name, text in files.items()})
    assert [program['source'] for program in result['programs']] == ['/repo/other.py']


def test_callable_export_keeps_assignment_and_follows_internal_import_to_separate_donor(tmp_path):
    files = {'library/__init__.py': 'from .parser import parse\n',
             'library/parser.py': 'class Parser:\n    def __call__(self, text):\n'
             '        from .producer import value\n        return value(text)\nparse = Parser()\n',
             'library/producer.py': 'class Value:\n    def __init__(self, name=None):\n'
             '        self.name=name\ndef value(text):\n    return Value(text)\n'
             'def unrelated():\n    raise RuntimeError("exclude")\n'}
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    body = 'from library import parse\nprint(parse("hello").name)\n'
    output = subprocess.run([sys.executable, '-c', body], cwd=tmp_path,
                            check=True, capture_output=True, text=True)
    assert output.stdout == 'hello\n'
    result = recover(body, {'/repo/' + name: text for name, text in files.items()})
    assert [(edge['depth'], edge['definition_api'].split('.')[-1]) for edge in result['connections']] == [(1, 'parse'), (2, 'value')]
    assert {edge['api'] for edge in result['connections']} == {'library.parse'}
    caller, producer = result['programs']
    assert caller['name'] == 'Parser.__call__'
    assert 'class Parser:' in caller['text'] and 'parse = Parser()' in caller['text']
    assert 'class Value:' not in caller['text']
    assert 'class Value:' in producer['text'] and 'def value' in producer['text']
    assert 'class Parser:' not in producer['text'] and 'unrelated' not in producer['text']
    edge = result['connections'][0]
    start, end = edge['resolution'][-1]['callable_export_range']
    assert files['library/parser.py'].encode()[start:end] == b'parse = Parser()'
    assert result['connections'][1]['definition_path'][0]['B'] == caller['id']
    assert result['connections'][1]['definition_path'][1]['call_source'] == producer['source'].replace('producer', 'parser')


def test_dependency_cycles_terminate_with_one_shortest_path_per_donor():
    result = recover('from one import f\nf(2)\n', {
        '/repo/one.py': 'def f(n):\n    from two import g\n    return g(n-1) if n else 0\n',
        '/repo/two.py': 'def g(n):\n    from one import f\n    return f(n-1) if n else 0\n'})
    assert len(result['programs']) == len(result['connections']) == 2
    assert sorted(edge['depth'] for edge in result['connections']) == [1, 2]
    assert result['metrics']['dependency_edges'] == 2


def test_star_export_filter_also_applies_to_reexports():
    result = recover('from bridge import hidden\nhidden()\n', {
        '/repo/bridge.py': 'from library import *\n',
        '/repo/library.py': '__all__=["visible"]\ndef hidden():\n    return 0\ndef visible():\n    return 1\n'})
    assert result['connections'] == []


def test_function_locals_do_not_leak_from_nested_scopes_and_methods_skip_class_scope():
    result = recover('from library import chosen\n'
                     'def f():\n    def nested():\n        chosen=1\n    return chosen()\n'
                     'class C:\n    chosen=1\n    def method(self):\n        return chosen()\n',
                     {'/repo/library.py': 'def chosen():\n    return 1\n'})
    # Both call sites resolve to the same donor; the rooted path is deduplicated.
    assert len(result['connections']) == 1
    assert result['programs'][0]['name'] == 'chosen'


def test_callable_class_rebinding_does_not_invent_instance_target():
    result = recover('from library import parse\nparse()\n', {
        '/repo/library.py': 'class Parser:\n    def __call__(self):\n        return 1\n'
        'parse=Parser()\nclass Parser:\n    def __call__(self):\n        return 2\n'})
    assert result['connections'] == []


def test_distinct_callable_instances_keep_their_own_export_receipt():
    text = ('class Parser:\n    def __init__(self, value):\n        self.value=value\n'
            '    def __call__(self):\n        return self.value\nfirst=Parser(1)\nsecond=Parser(2)\n')
    result = recover('from library import first,second\nfirst()\nsecond()\n', {'/repo/library.py': text})
    assert len(result['programs']) == 2
    assert len({program['id'] for program in result['programs']}) == 2
    for connection in result['connections']:
        donor = next(p for p in result['programs'] if p['id'] == connection['B'])
        start, end = connection['resolution'][-1]['callable_export_range']
        assert text[start:end] in donor['text']


def test_dynamic_star_export_list_is_not_assumed_static():
    result = recover('from library import *\nchosen()\n', {
        '/repo/library.py': '__all__=["chosen"]\n__all__.clear()\ndef chosen():\n    return 1\n'})
    assert result['connections'] == []


def test_match_capture_shadows_import():
    result = recover('from library import chosen\nmatch (lambda: 2):\n    case chosen:\n        chosen()\n',
                     {'/repo/library.py': 'def chosen():\n    return 1\n'})
    assert result['connections'] == []


def test_multiple_star_providers_do_not_assert_both_are_the_called_definition():
    result = recover('from one import *\nfrom two import *\nchosen()\n', {
        '/repo/one.py': 'def chosen():\n    return 1\n',
        '/repo/two.py': 'def chosen():\n    return 2\n'})
    assert result['connections'] == []
    assert result['unresolved'][0]['kind'] == 'ambiguous_python_call_import'
