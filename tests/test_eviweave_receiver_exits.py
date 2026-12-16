import ast
import hashlib

import pytest

from eviweave.receiver_exits import join_receiver_exits, receiver_exit_rows


def plans(normal, guarded, method='def read(self):\n        pass', *, guarded_ranges=None):
    implementation = 'class Handle:\n    ' + method + '\n'
    texts = {'impl': implementation, 'normal': normal, 'guarded': guarded}
    sources = {sid: {'path': f'/app/{sid}.py', 'text': text,
                     'sha256': hashlib.sha256(text.encode()).hexdigest()} for sid, text in texts.items()}
    submitted = {s['path']: s['sha256'] for s in sources.values()}
    programs = [{'id': k, 'path': sources[k]['path'], 'kind': 'formal_test', 'name': 'test_use',
                 'source': k, 'body_range': (0, len(texts[k].encode())),
                 'ranges': [(0, len(texts[k].encode()))]} for k in ('normal', 'guarded')]
    if guarded_ranges is not None:
        programs[1]['ranges'] = guarded_ranges
    patch = 'diff --git a/impl.py b/impl.py\n--- a/impl.py\n+++ b/impl.py\n@@ -3 +3 @@\n-        return\n+        pass\n'
    rows, _ = receiver_exit_rows(programs, sources, submitted, patch)
    return join_receiver_exits(rows, {'normal'})


NORMAL = """from impl import Handle
def test_use():
    r = Handle(mode={'format': 'x'}, data=b'ok')
    r.read()
    assert r.closed
"""
GUARDED = """from impl import Handle as Factory
from pytest import raises as trap
def test_use():
    q = Factory(mode={'format': 'x'}, data=b'bad')
    with trap(ValueError):
        q.read()
"""


def test_alias_names_can_change_but_import_object_and_observation_order_survive():
    plan, = plans(NORMAL, GUARDED)
    assert plan['missing_post_reads'] == ('closed',)
    assert plan['preserved_settings'] == ((('mode', "'format'"), "'x'"),)
    assert ast.parse(GUARDED.encode()[slice(*plan['exceptional_use']['guard_range'])]).body
    start, stop = plan['normal_use']['observations'][0][1:]
    assert NORMAL.encode()[start:stop] == b'r.closed'
    renamed, = plans(NORMAL.replace('r =', 'response =').replace('r.', 'response.'), GUARDED)
    assert renamed['normal_use']['target'] == plan['normal_use']['target']
    assert renamed['missing_post_reads'] == plan['missing_post_reads']


def test_change_in_receiver_or_exit_phase_destroys_the_connection():
    assert not plans(NORMAL.replace('    r.read()\n    assert r.closed', '    assert r.closed\n    r.read()'), GUARDED)
    assert not plans(NORMAL.replace('    assert', '    r = Handle()\n    assert'), GUARDED)
    assert not plans(NORMAL, GUARDED.replace('    with trap', '    q.read()\n    with trap'))
    assert not plans(NORMAL, GUARDED + '    assert q.closed\n')
    assert not plans(NORMAL, GUARDED.replace('from pytest', 'from something_else'))
    assert not plans(NORMAL.replace('assert r.closed', 'assert True, r.closed'), GUARDED)


def test_only_explicit_unchanged_settings_are_supported():
    changed, = plans(NORMAL, GUARDED.replace("'format': 'x'", "'format': 'y'"))
    assert not changed['preserved_settings']
    dynamic, = plans(NORMAL, GUARDED.replace("'format': 'x'", "'format': 'x', **options"))
    assert not dynamic['preserved_settings']


GENERATOR = 'def read(self):\n        yield 1'
STREAM = NORMAL.replace('    r.read()', '    it = r.read()\n    assert next(it) == 1')


@pytest.mark.parametrize('expression', [
    'q.read()', 'iter(q.read())', 'assert True, list(q.read())',
    'assert True or list(q.read())', 'assert 1 > 2 > list(q.read())',
    'list(x for x in [q.read()])', 'lambda: list(q.read())',
])
def test_lazy_generator_has_no_guarded_activation(expression):
    assert not plans(STREAM, GUARDED.replace('q.read()', expression), GENERATOR)


def test_guard_can_consume_returned_iterator_by_alias_but_not_after_reassignment():
    saved = GUARDED.replace('    with trap', '    it = q.read()\n    alias = it\n    with trap')
    saved = saved.replace('        q.read()', '        list(alias)')
    plan, = plans(STREAM, saved, GENERATOR)
    for key, text, name in [('normal_use', STREAM, 'next(it)'), ('exceptional_use', saved, 'list(alias)')]:
        site = plan[key]
        assert text.encode()[slice(*site['activation_range'])].decode() == name
        assert site['declaration_mode'] == 'generator'
    assert not plans(STREAM, saved.replace('    with trap', '    alias = ()\n    with trap'), GENERATOR)
    assert not plans(STREAM, saved.replace('    with trap', '    q = Handle()\n    with trap'), GENERATOR)
    assert not plans(STREAM, saved.replace('list(alias)', 'helper(alias)'), GENERATOR)


def test_builtin_scope_and_consumption_interval_must_be_present():
    consume = GUARDED.replace('q.read()', 'list(q.read())')
    assert plans(STREAM, consume, GENERATOR)
    assert not plans(STREAM, consume.replace('def test_use():', 'def test_use(list):'), GENERATOR)
    assert not plans(STREAM, consume.replace('    with trap', '    list = lambda x: x\n    with trap'), GENERATOR)
    renamed = consume.replace('from pytest', 'from builtins import list as drain\nfrom pytest').replace('list(q.read())', 'drain(q.read())')
    assert plans(STREAM, renamed, GENERATOR)
    assert not plans(STREAM, consume, GENERATOR, guarded_ranges=[(0, consume.index('    with trap'))])


@pytest.mark.parametrize('method, built, activated', [
    ('async def read(self):\n        return 1', 'await r.read()', 'await q.read()'),
    ('async def read(self):\n        yield 1', 'await anext(r.read())', 'await anext(q.read())'),
])
def test_async_method_requires_its_own_activation(method, built, activated):
    a = NORMAL.replace('def test_use():', 'async def test_use():').replace('r.read()', built)
    b = GUARDED.replace('def test_use():', 'async def test_use():')
    assert plans(a, b.replace('q.read()', activated), method)
    assert not plans(a, b, method)
    assert not plans(a, b.replace('q.read()', 'list(q.read())'), method)
