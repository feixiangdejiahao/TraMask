"""Real Node modules exercise cyclic source routes and conditional exports."""
from collections import Counter
import hashlib
import importlib
import json
import subprocess

import pytest

from eviweave.program_search import program_profile
from eviweave.source_task_entries import source_task_entries

module = importlib.import_module('eviweave.source_task_entries')


def helper_graph(edges, escape, *, dormant=False):
    text = 'import {patchPoint} from "./impl.js";\n' if escape is not None or dormant else ''
    for number, children in edges.items():
        text += f'export function h{number}(x,n){{\n'
        for child in children:
            text += f' if(n>0)h{child}(x,n-1);\n'
        if dormant and number == 0:
            text += ' const unused=()=>patchPoint(x);\n'
        text += (' return patchPoint(x);\n' if number == escape else ' return x;\n') + '}\n'
    return text


def experiment(tmp_path, helpers, roots, *, package=None, extra=()):
    before = 'export function patchPoint(x){return x;}\n'
    after = 'export function patchPoint(x){return "["+x+"]";}\n'
    imported = ','.join(dict.fromkeys('h' + str(root) for root in roots))
    spelling = 'example' if package is not None else '../src/helpers.js'
    code = (f'import {{{imported}}} from "{spelling}";\n'
            'console.log(JSON.stringify([' + ','.join(f'h{root}("input",0)' for root in roots) + ']));\n')
    texts = {'src/impl.js': before, 'src/helpers.js': helpers, 'test/probe.test.js': code,
             'package.json': json.dumps({'type': 'module', **({} if package is None else package)}), **dict(extra)}
    for name, text in texts.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    texts['src/impl.js'] = after
    (tmp_path / 'src/impl.js').write_text(after)
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {name: {'path': str(tmp_path / name), 'text': text,
        'sha256': hashlib.sha256(text.encode()).hexdigest()} for name, text in texts.items()}
    program = {'id': 'probe', 'source': 'test/probe.test.js', 'path': sources['test/probe.test.js']['path'],
        'text': code, 'sha256': sources['test/probe.test.js']['sha256'], 'name': 'probe', 'kind': 'formal_test',
        'ranges': [[0, len(code)]], 'body_range': [0, len(code)], 'parts': [], 'support_sources': ['test/probe.test.js']}
    submitted = {source['path']: source['sha256'] for source in sources.values()}
    return sources, program, patch, submitted


def run_node(directory, *, conditions=False):
    completed = subprocess.run(['node', *(['--conditions=source'] if conditions else []), 'test/probe.test.js'],
        cwd=directory, check=True, capture_output=True, text=True, timeout=20)
    return json.loads(completed.stdout)


def old_js_routes(roots, changed, submitted, parsed, index):
    routes = {}

    def route(identity, visiting=frozenset()):
        if identity in visiting or identity is None:
            return False
        if identity in routes:
            return True
        if identity in changed:
            routes[identity] = None, {'path': identity[0], 'name': identity[1], 'range': identity[2],
                'sha256': submitted[identity[0]]['sha256'], 'basis': 'changed_callable_body'}
            return True
        path = identity[0]
        if path not in submitted:
            return False
        file = parsed(path)
        if file.root.has_error or identity not in file.callables:
            return False
        for call in file.direct_calls(file.callables[identity][1]):
            target = file.reference(call.child_by_field_name('function'), index)
            if route(target, visiting | {identity}):
                routes[identity] = target, (identity, call)
                return True
        return False

    for identity in roots:
        route(identity)
    return routes


def entry_set(result):
    return {(program, row['api'], row['profile'])
            for program, rows in result['entries'].items() for row in rows}


@pytest.mark.parametrize(('edges', 'escape', 'roots', 'dormant'), [
    ({0: [1], 1: [0]}, None, [0], False),
    ({0: [1], 1: [0]}, 0, [0, 1], False),
    ({0: [1, 2], 1: [3], 2: [3], 3: [1]}, 2, [0], False),
    ({0: [1], 1: [0]}, None, [0], True),
])
def test_real_js_cycles_match_the_finite_old_entry_set(tmp_path, monkeypatch, edges, escape, roots, dormant):
    sources, program, patch, submitted = experiment(tmp_path, helper_graph(edges, escape, dormant=dormant), roots)
    assert run_node(tmp_path) == ['[input]' if root == escape else 'input' for root in roots]
    analysis = program_profile(program)
    actual = source_task_entries([program], [analysis], patch, sources, submitted)
    with monkeypatch.context() as old:
        old.setattr(module, '_js_source_routes', old_js_routes)
        expected = source_task_entries([program], [analysis], patch, sources, submitted)
    assert entry_set(actual) == entry_set(expected)
    assert bool(actual['entries']) == (escape is not None)
    for row in actual['entries'].get('probe', ()):
        for receipt in row['receipts']:
            assert receipt['source_path'][-1]['name'] == 'patchPoint'
            identities = [(step['path'], step['name'], tuple(step['range'])) for step in receipt['source_path']]
            assert len(identities) == len(set(identities))


def test_dense_js_closed_graph_expands_each_callable_once(tmp_path, monkeypatch):
    edges = {number: [other for other in range(26) if other != number] for number in range(26)}
    sources, program, patch, submitted = experiment(tmp_path, helper_graph(edges, None), [0])
    assert run_node(tmp_path) == ['input']
    expanded = Counter()
    ordinary = module._CallableFile.direct_calls

    def counted(file, function):
        if file.path.endswith('/src/helpers.js'):
            expanded[function.start_byte, function.end_byte] += 1
        return ordinary(file, function)

    monkeypatch.setattr(module._CallableFile, 'direct_calls', counted)
    result = source_task_entries([program], [program_profile(program)], patch, sources, submitted)
    assert not result['entries']
    assert len(expanded) == 26 and set(expanded.values()) == {1}


def test_js_condition_specific_export_graphs_do_not_share_reachability(tmp_path):
    edges = {0: [1], 1: [0]}
    sources, formal, patch, submitted = experiment(tmp_path, helper_graph(edges, 0), [0],
        package={'name': 'example', 'exports': {'.': {'source': './src/helpers.js', 'default': './dist/helpers.js'}},
                 'mocha': {'node-option': 'conditions=source'}},
        extra=[('dist/helpers.js', helper_graph(edges, None))])
    assert run_node(tmp_path, conditions=True) == ['[input]']
    assert run_node(tmp_path) == ['input']
    direct = {**formal, 'id': 'direct', 'kind': 'direct_script'}
    analyses = [program_profile(program) for program in (formal, direct)]
    result = source_task_entries([formal, direct], analyses, patch, sources, submitted)
    assert set(result['entries']) == {'probe'}
    receipt = result['entries']['probe'][0]['receipts'][0]
    assert receipt['module_conditions']['conditions'] == ('source',)
    assert receipt['source_path'][0]['path'].endswith('/src/helpers.js')


@pytest.mark.parametrize('nodes', [50, 100, 200])
@pytest.mark.parametrize('multiple_roots', [False, True])
def test_long_js_chains_store_successors_and_expand_only_actual_roots(tmp_path, monkeypatch, nodes, multiple_roots):
    edges = {number: [number + 1] if number + 1 < nodes else [] for number in range(nodes)}
    roots = [0, nodes // 2, 0] if multiple_roots else [0]
    sources, program, patch, submitted = experiment(tmp_path, helper_graph(edges, nodes - 1), roots)
    assert run_node(tmp_path) == ['input'] * len(roots)
    sizes, expansions = [], []
    js_routes, source_path = module._js_source_routes, module._source_path

    def stored(*args):
        routes = js_routes(*args)
        assert all(isinstance(link, tuple) and len(link) == 2 for link in routes.values())
        sizes.append(len(routes))
        return routes

    def expanded(identity, routes, station):
        path = source_path(identity, routes, station)
        expansions.append((identity, len(path)))
        return path

    monkeypatch.setattr(module, '_js_source_routes', stored)
    monkeypatch.setattr(module, '_source_path', expanded)
    result = source_task_entries([program], [program_profile(program)], patch, sources, submitted)
    assert sizes == [nodes + 1]
    assert sorted(length for _, length in expansions) == sorted(nodes - root + 1 for root in set(roots))
    assert len(expansions) == len({identity for identity, _ in expansions}) == len(set(roots))
    receipts = [receipt for row in result['entries'][program['id']] for receipt in row['receipts']]
    assert len(receipts) == len(roots)
    assert sorted(len(receipt['source_path']) for receipt in receipts) == sorted(nodes - root + 1 for root in roots)
