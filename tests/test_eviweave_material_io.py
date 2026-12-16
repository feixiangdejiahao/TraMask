"""Shared helper storage preserves real recovered roots and source versions."""
import gzip
import json
import os
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.material_io import read_material_programs, write_material_programs
from eviweave.validation_programs import recover_validation_programs


def recovered_roots():
    helper = 'package p\nfunc shared(v string) string { return leaf(v) }\n'
    sources = {'helper': {'path': '/app/helper.go', 'raw': helper.encode()}}
    carriers = []
    for version in ('old', 'new'):
        text = ('package p\nimport "testing"\n'
                f'func leaf(v string) string {{ return "{version}:"+v }}\n')
        for name, value in [('TestOne', 'one'), ('TestTwo', 'two')]:
            text += (f'func {name}(t *testing.T) {{ '
                     f'if got:=shared("{value}");got!="{version}:{value}"{{t.Fatal(got)}} }}\n')
        raw = text.encode()
        sources[version] = {'path': '/app/consumer_test.go', 'raw': raw}
        for node in _parser('.go').parse(raw).root_node.named_children:
            if node.type == 'function_declaration' and node.child_by_field_name('name').text.startswith(b'Test'):
                carriers.append({'id': version + ':' + node.child_by_field_name('name').text.decode(),
                    'source': version, 'name': node.child_by_field_name('name').text.decode(),
                    'start': node.start_byte, 'end': node.end_byte, 'kind': 'formal_test', 'execution_actions': []})
    result = recover_validation_programs(carriers, sources)
    assert not result['unresolved']
    return sources, result['programs']


def nested_leaf(program):
    return next(edge for edge in program['helper_dependencies']
                if edge['reference']['source'] == 'helper' and edge['reference']['text'] == 'leaf')


def test_real_go_roots_share_immutable_receipts_without_merging_historical_versions(tmp_path):
    sources, programs = recovered_roots()
    for version in ('old', 'new'):
        directory = tmp_path / version
        directory.mkdir()
        (directory / 'go.mod').write_text('module example.org/helper\ngo 1.22\n')
        (directory / 'consumer_test.go').write_bytes(sources[version]['raw'])
        (directory / 'helper.go').write_bytes(sources['helper']['raw'])
        completed = subprocess.run(['go', 'test', './...'], cwd=directory, check=True,
            capture_output=True, text=True, timeout=60,
            env={**os.environ, 'GOTOOLCHAIN': 'local', 'GOCACHE': str(tmp_path / 'go-build')})
        assert 'ok' in completed.stdout
    assert nested_leaf(programs[0]) is nested_leaf(programs[1])
    assert nested_leaf(programs[2]) is nested_leaf(programs[3])
    old, new = nested_leaf(programs[0]), nested_leaf(programs[2])
    assert old is not new
    assert old['declaration']['source'] == 'old' and new['declaration']['source'] == 'new'
    assert old['reference'] is new['reference'] and old['invocation'] is new['invocation']
    for program in programs:
        assert ('old:' if program['source'] == 'old' else 'new:') in program['text']

    agent, repository = [programs[0], programs[2]], [programs[1], programs[3]]
    storage = tmp_path / 'storage'
    storage.mkdir()
    stats = write_material_programs(storage, iter(agent), iter(repository))
    restored_agent, restored_repository = read_material_programs(storage)
    assert (restored_agent, restored_repository) == (agent, repository)
    assert nested_leaf(restored_agent[0]) is nested_leaf(restored_repository[0])
    assert nested_leaf(restored_agent[1]) is nested_leaf(restored_repository[1])
    assert stats == {'agent_programs': 2, 'repository_programs': 2, 'helper_edges': 6}
    with gzip.open(storage / 'programs.json.gz', 'rt') as stream:
        encoded = json.load(stream)
    assert all(type(index) is int for row in encoded for index in row['helper_dependencies'])
    assert all(isinstance(edge, dict) for program in agent for edge in program['helper_dependencies'])


def test_empty_and_absent_helper_fields_remain_distinct_after_storage(tmp_path):
    sources = {'python': {'path': '/app/test_plain.py', 'raw': b'def test_plain():\n    assert True\n'},
               'go': {'path': '/app/plain_test.go', 'raw': b'package p\nimport "testing"\nfunc TestPlain(t *testing.T){}'}}
    carriers = [{'id': sid, 'source': sid, 'name': 'plain', 'start': 0, 'end': len(source['raw']),
                 'kind': 'formal_test', 'execution_actions': []} for sid, source in sources.items()]
    python, go = recover_validation_programs(carriers, sources)['programs']
    assert 'helper_dependencies' not in python and go['helper_dependencies'] == []
    write_material_programs(tmp_path, [python], [go])
    assert read_material_programs(tmp_path) == ([python], [go])


def test_one_logical_edge_cannot_discard_a_different_complete_payload(tmp_path):
    _, programs = recovered_roots()
    original = programs[0]
    edges = [dict(edge) for edge in original['helper_dependencies']]
    edges[0]['argument_basis'] = 'different payload for the same source coordinates'
    changed = {**original, 'helper_dependencies': edges}
    with pytest.raises(AssertionError, match='complete payload'):
        write_material_programs(tmp_path, [original], [changed])
