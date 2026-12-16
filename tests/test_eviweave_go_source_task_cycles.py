"""Real Go material call graphs retain entry sets without simple-path search."""
from collections import ChainMap, Counter
import hashlib
import importlib
import os
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.program_search import program_profile
from eviweave.source_task_entries import source_task_entries
from eviweave.validation_programs import recover_validation_programs
from test_eviweave_go_source_task_entries import experiment, select

module = importlib.import_module('eviweave.source_task_entries')


def helper_graph(edges, escape):
    text = 'package probe_test\n'
    if escape is not None:
        text += 'import e "example.org/probe/engine"\n'
    for number, children in edges.items():
        text += f'func h{number}(input string, n int) string {{\n'
        for child in children:
            text += f' if n>0 {{ _ = h{child}(input,n-1) }}\n'
        text += (' return e.NewCompiler().Compile(input)\n' if escape == number else ' return input\n')
        text += '}\n'
    return text


def probe_body(roots, escape):
    calls = ''.join(f'if got:=h{root}("input",0);got!="'
                    + ('[input]' if root == escape else 'input') + '"{t.Fatal(got)};'
                    for root in roots)
    return 'func TestProbe(t *testing.T){' + calls + '}'


def run_go(directory):
    completed = subprocess.run(['go', 'test', './...'], cwd=directory, check=True,
        capture_output=True, text=True, timeout=60,
        env={**os.environ, 'GOTOOLCHAIN': 'local', 'GOCACHE': str(directory / 'go-build')})
    assert 'ok' in completed.stdout


def entry_set(result):
    return {(program, row['api'], row['profile'])
            for program, rows in result['entries'].items() for row in rows}


def old_material_routes(index, roots, production_routes):
    """The former bounded-test oracle, used only on small finite graphs."""
    routes = {}

    def route(declaration, visiting=frozenset()):
        identity = declaration['id']
        if identity in production_routes:
            return True
        if identity in visiting or not index.in_material(identity[0], identity[1:3]):
            return False
        if identity in routes:
            return True
        for call in module._go_direct_calls(declaration):
            target = index.call(declaration['file'], call)
            if target is not None:
                if route(target[0], visiting | {identity}):
                    routes[identity] = target[0]['id'], (declaration, call, target[0], target[1])
                    return True
        return False

    for root in roots:
        route(root)
    return ChainMap(routes, production_routes)


@pytest.mark.parametrize(('edges', 'escape', 'roots'), [
    ({0: [1], 1: [0]}, None, [0]),
    ({0: [1], 1: [0]}, 0, [0, 1]),
    ({0: [1, 2], 1: [3], 2: [3], 3: [1]}, None, [0]),
    ({0: [1, 2], 1: [3], 2: [3], 3: [1]}, 2, [0]),
])
def test_real_cyclic_and_diamond_helpers_agree_with_the_finite_old_entry_set(
        tmp_path, monkeypatch, edges, escape, roots):
    sources, program, patch = experiment(tmp_path, helper_graph(edges, escape), probe_body(roots, escape))
    run_go(tmp_path)
    actual, _ = select(sources, program, patch)
    with monkeypatch.context() as old:
        old.setattr(module, '_go_material_routes', old_material_routes)
        expected, _ = select(sources, program, patch)
    assert entry_set(actual) == entry_set(expected)
    assert bool(actual['entries']) == (escape is not None)
    if roots == [0, 1]:
        assert {row['api'] for row in actual['entries'][program['id']]} == {'h0', 'h1'}
    for rows in actual['entries'].values():
        for row in rows:
            for receipt in row['receipts']:
                path = receipt['source_path']
                identities = [(step['source'], *step['range'], step['name']) for step in path]
                assert len(identities) == len(set(identities))
                assert path[-1]['name'] == 'Compile'


def test_dense_closed_helper_graph_expands_each_actual_callable_once(tmp_path, monkeypatch):
    edges = {number: [other for other in range(26) if other != number] for number in range(26)}
    sources, program, patch = experiment(tmp_path, helper_graph(edges, None), probe_body([0], None))
    run_go(tmp_path)
    expanded = Counter()
    ordinary = module._go_direct_calls

    def counted(declaration):
        if declaration['file'].sid == 'helper_test.go':
            expanded[declaration['id']] += 1
        return ordinary(declaration)

    monkeypatch.setattr(module, '_go_direct_calls', counted)
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets
    assert len(expanded) == 26 and set(expanded.values()) == {1}


def test_cycle_cannot_borrow_an_escape_outside_the_material_slice(tmp_path):
    helper = helper_graph({0: [1], 1: [0, 2], 2: []}, 2)
    sources, program, patch = experiment(tmp_path, helper, probe_body([0], 2))
    run_go(tmp_path)
    before, _ = select(sources, program, patch)
    assert before['entries']
    nodes = _parser('.go').parse(helper.encode()).root_node.named_children
    program['parts'][0]['ranges'] = [[node.start_byte, node.end_byte] for node in nodes
        if node.type in {'package_clause', 'import_declaration'} or node.type == 'function_declaration'
        and node.child_by_field_name('name').text != b'h2']
    after, targets = select(sources, program, patch)
    assert not after['entries'] and not targets


def test_cyclic_helpers_keep_two_bound_historical_versions_separate(tmp_path, monkeypatch):
    edges = {0: [1], 1: [0]}
    sources, _, patch = experiment(tmp_path, helper_graph(edges, None), probe_body([0], None))
    programs = []
    for version, escape in [('old', None), ('new', 0)]:
        helper, body = helper_graph(edges, escape), probe_body([0], escape)
        entry = 'package probe_test\nimport "testing"\n' + body + '\n'
        own = {version + '-entry': {**sources['consumer_test.go'], 'text': entry},
               version + '-helper': {**sources['helper_test.go'], 'text': helper}}
        for source in own.values():
            source['sha256'] = hashlib.sha256(source['text'].encode()).hexdigest()
        raw = {identity: {'path': source['path'], 'raw': source['text'].encode()}
               for identity, source in own.items()}
        start = entry.index(body)
        recovered = recover_validation_programs([{'id': version, 'source': version + '-entry',
            'name': 'TestProbe', 'kind': 'formal_test', 'start': start, 'end': start + len(body),
            'execution_actions': []}], raw)
        assert not recovered['unresolved']
        programs.extend(recovered['programs'])
        sources.update(own)
        (tmp_path / 'consumer_test.go').write_text(entry)
        (tmp_path / 'helper_test.go').write_text(helper)
        run_go(tmp_path)
    del sources['consumer_test.go'], sources['helper_test.go']
    analyses = [program_profile(program) for program in programs]
    submitted = {source['path']: source['sha256'] for source in sources.values()}
    actual = source_task_entries(programs, analyses, patch, sources, submitted)
    with monkeypatch.context() as old:
        old.setattr(module, '_go_material_routes', old_material_routes)
        expected = source_task_entries(programs, analyses, patch, sources, submitted)
    assert entry_set(actual) == entry_set(expected)
    assert set(actual['entries']) == {programs[1]['id']}
    receipt = actual['entries'][programs[1]['id']][0]['receipts'][0]
    assert receipt['source_path'][0]['source'] == 'new-helper'


@pytest.mark.parametrize('nodes', [50, 100, 200])
@pytest.mark.parametrize('multiple_roots', [False, True])
def test_long_go_chains_store_successors_and_expand_only_actual_roots(tmp_path, monkeypatch, nodes, multiple_roots):
    edges = {number: [number + 1] if number + 1 < nodes else [] for number in range(nodes)}
    roots = [0, nodes // 2, 0] if multiple_roots else [0]
    sources, program, patch = experiment(tmp_path, helper_graph(edges, nodes - 1), probe_body(roots, nodes - 1))
    run_go(tmp_path)
    sizes, expansions = [], []
    material_routes, source_path = module._go_material_routes, module._source_path

    def stored(index, actual_roots, production_routes):
        routes = material_routes(index, actual_roots, production_routes)
        assert all(isinstance(link, tuple) and len(link) == 2 for link in routes.values())
        sizes.append(len(routes))
        return routes

    def expanded(identity, routes, station):
        path = source_path(identity, routes, station)
        expansions.append((identity, len(path)))
        return path

    monkeypatch.setattr(module, '_go_material_routes', stored)
    monkeypatch.setattr(module, '_source_path', expanded)
    result, _ = select(sources, program, patch)
    assert sizes == [nodes + 1]
    assert sorted(length for _, length in expansions) == sorted(nodes - root + 1 for root in set(roots))
    assert len(expansions) == len({identity for identity, _ in expansions}) == len(set(roots))
    receipts = [receipt for row in result['entries'][program['id']] for receipt in row['receipts']]
    assert len(receipts) == len(roots)
    assert sorted(len(receipt['source_path']) for receipt in receipts) == sorted(nodes - root + 1 for root in roots)


@pytest.mark.parametrize('nodes', [50, 200])
def test_go_production_suffixes_also_store_only_one_successor(tmp_path, monkeypatch, nodes):
    chain = 'package engine\n' + '\n'.join(
        f'func P{number}(input string) string {{return '
        + (f'P{number+1}(input)' if number + 1 < nodes else 'NewCompiler().Compile(input)') + '}'
        for number in range(nodes))
    (tmp_path / 'engine').mkdir()
    (tmp_path / 'engine/chain.go').write_text(chain)
    helper = ('package probe_test\nimport e "example.org/probe/engine"\n'
              'func h0(input string,n int)string{return e.P0(input)}\n')
    sources, program, patch = experiment(tmp_path, helper, probe_body([0], 0))
    sources['engine/chain.go'] = {'path': str(tmp_path / 'engine/chain.go'), 'text': chain,
        'sha256': hashlib.sha256(chain.encode()).hexdigest()}
    run_go(tmp_path)
    sizes = []
    ordinary = module._reverse_source_routes

    def counted(callers, routes):
        links = ordinary(callers, routes)
        assert all(isinstance(link, tuple) and len(link) == 2 for link in links.values())
        sizes.append(len(links))
        return links

    monkeypatch.setattr(module, '_reverse_source_routes', counted)
    result, _ = select(sources, program, patch)
    assert sizes == [nodes + 1, 2]
    receipt, = result['entries'][program['id']][0]['receipts']
    assert len(receipt['source_path']) == nodes + 2
    assert receipt['source_path'][0]['name'] == 'h0' and receipt['source_path'][-1]['name'] == 'Compile'
