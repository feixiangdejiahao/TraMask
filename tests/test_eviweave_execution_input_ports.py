"""Observed checker consumption supplies an operation outside its Go fixture."""
import gzip
import hashlib
import json

from test_eviweave_source_recovery import recorded_example

from eviweave.execution_input_ports import (
    add_execution_input_pairs,
    execution_input_materials,
    input_structure,
    merge_execution_input_projection,
)
from eviweave.program_search import program_profile
from eviweave.material_io import read_material_programs
from eviweave.uniform_material_selection import rank_uniform_materials


def read(path):
    with gzip.open(path, 'rt') as stream:
        return json.load(stream)


def collected_runtime(tmp_path):
    target, _ = recorded_example(tmp_path)
    programs, _ = read_material_programs(target)
    sources = read(target / 'sources.json.gz')
    executions = read(target / 'observed_executions.json.gz')
    return programs, sources, executions, execution_input_materials(programs, executions, sources)


def test_real_consumers_bind_input_ports_and_keep_commands_as_receipts(tmp_path):
    programs, _, executions, result = collected_runtime(tmp_path)
    indices = {program['path']: index for index, program in enumerate(programs)}
    left, right, other = [indices['/app/' + name] for name in (
        'fixture_a.go', 'fixture_b.go', 'fixture_other.go')]
    pairs = {(pair['a'], pair['b']) for pair in result['candidate_pairs']}
    assert (left, right) in pairs
    assert (left, other) not in pairs
    assert (right, other) not in pairs
    assert (indices['/app/case.opaque'], left) not in pairs
    assert all(program['path'] != '/app/never.opaque' for program in programs)
    for index in (left, right):
        before, after = programs[index], result['programs'][index]
        assert before['text'] == after['text'] and before['ranges'] == after['ranges']
        assert after['parts'] and not before['parts']
        for part in after['parts']:
            artifact = result['derived_sources'][part['source']]
            assert artifact['kind'] == 'recorded_execution'
            assert hashlib.sha256(artifact['text'].encode()).hexdigest() == artifact['sha256']
            saved = json.loads(artifact['text'])
            assert saved['argv'][0] in {'./consumer', 'alternate-a', 'alternate-b'}
            assert saved['executable_version']['path'] == '/app/consumer'
            assert saved['kind'] == 'recorded_execution'
        row, = next(iter(result['projection']['programs'][index].values()))
        assert row['receipt']['operation_ranges'] == ()
        assert row['receipt']['operation_receipt']['kind'] == 'execution'
        assert row['receipt']['input_structure_status'] == 'parsed'
        assert 'arg1' in dict(row['ports'])
    left_facts = input_structure(programs[left])['facts']
    right_facts = input_structure(programs[right])['facts']
    assert ('import_syntax', 'import_spec', 'sample "math"') in left_facts
    assert ('ast_leaf', 'comment', '// Alpha uses [sample.Sin].') in left_facts
    assert ('ast_leaf', 'comment', '// Beta uses [sample.Pi].') in right_facts
    assert ('ast_leaf', 'field_identifier', 'Count') in left_facts
    assert ('ast_leaf', 'field_identifier', 'Label') in right_facts
    alternate = {api for api, rows in result['projection']['programs'][left].items()
                 if any(executions[row['receipt']['operation_receipt']['execution']]['argv'][0] == 'alternate-a'
                        for row in rows)}
    assert alternate and not alternate & result['projection']['programs'][right].keys()
    assert not program_profile(programs[left])['operations']
    ranked = rank_uniform_materials(result['programs'], [left],
        [pair for pair in result['candidate_pairs'] if (pair['a'], pair['b']) == (left, right)],
        result['projection'], budget=1, a_only_indices=[], relation_unit='context_pair')
    choice, = ranked['choices']
    assert (choice['a'], choice['b']) == (left, right)
    implicit = indices['/app/implicit.opaque']
    row, = next(iter(result['projection']['programs'][implicit].values()))
    assert 'file_input' in dict(row['ports'])
    assert row['receipt']['input_structure_status'] == 'unsupported_source_format'
    assert all(not source['argument_bindings'] for source in row['receipt']['input_sources'])


def test_projection_merge_keeps_real_receipts_and_reassigns_local_signatures(tmp_path):
    programs, _, executions, runtime = collected_runtime(tmp_path)
    indices = {program['path']: index for index, program in enumerate(programs)}
    left, right = indices['/app/fixture_a.go'], indices['/app/fixture_b.go']

    def row(index, argv0):
        return next(row for rows in runtime['projection']['programs'][index].values() for row in rows
                    if executions[row['receipt']['operation_receipt']['execution']]['argv'][0] == argv0)

    ordinary = {**row(left, './consumer'), 'signature': 0}
    extra_left = {**row(left, 'alternate-a'), 'signature': 0}
    extra_same = {**row(left, './consumer'), 'signature': 1}
    extra_right = {**row(right, './consumer'), 'signature': 2}
    projection = {'programs': [{} for _ in programs], 'port_signatures': 1,
                  'unresolved': [{'reason': 'ordinary_projection_marker'}], 'unresolved_ports': [],
                  'lexical_targets': True, 'retained_metadata': {'mode': 'ordinary'}}
    projection['programs'][left] = {ordinary['api']: [ordinary]}
    execution_projection = {'programs': [{} for _ in programs], 'port_signatures': 3,
                            'unresolved': [{'reason': 'execution_projection_marker'}],
                            'unresolved_ports': [{'reason': 'execution_port_marker'}],
                            'lexical_targets': False}
    execution_projection['programs'][left] = {extra_left['api']: [extra_left], extra_same['api']: [extra_same]}
    execution_projection['programs'][right] = {extra_right['api']: [extra_right]}
    merged = merge_execution_input_projection(projection, execution_projection)
    assert merged is projection
    kept, same = merged['programs'][left][ordinary['api']]
    added, = merged['programs'][left][extra_left['api']]
    assert kept['signature'] != added['signature']
    assert kept['signature'] == same['signature']
    assert merged['port_signatures'] == 3
    assert kept['receipt'] == ordinary['receipt'] and same['receipt'] == extra_same['receipt']
    assert added['receipt'] == extra_left['receipt']
    assert merged['programs'][right][extra_right['api']][0]['receipt'] == extra_right['receipt']
    assert extra_left['signature'] == 0 and extra_same['signature'] == 1 and extra_right['signature'] == 2
    assert merged['lexical_targets'] is True
    assert merged['retained_metadata'] == {'mode': 'ordinary'}
    assert merged['unresolved'] == [{'reason': 'ordinary_projection_marker'},
                                    {'reason': 'execution_projection_marker'}]
    assert merged['unresolved_ports'] == [{'reason': 'execution_port_marker'}]


def test_pair_merge_uses_augmented_bytes_and_only_adds_agent_left_endpoints(tmp_path):
    programs, sources, _, runtime = collected_runtime(tmp_path)
    indices = {program['path']: index for index, program in enumerate(programs)}
    left, right, other = [indices['/app/' + name] for name in (
        'fixture_a.go', 'fixture_b.go', 'fixture_other.go')]
    pairs = []
    assert add_execution_input_pairs(pairs, runtime, [left]) == 1
    assert [(pair['a'], pair['b']) for pair in pairs] == [(left, right)]
    actual_common = pairs[0]['common']
    pairs = [{'a': left, 'b': right, 'common': ('ordinary-port',), 'bytes': 0,
              'retained_metadata': 'ordinary-pair'},
             {'a': other, 'b': left, 'common': ('existing-other-port',), 'bytes': 0}]
    assert add_execution_input_pairs(pairs, runtime, [left]) == 0
    assert len(pairs) == 2
    assert set(pairs[0]['common']) == {'ordinary-port', *actual_common}
    assert pairs[0]['retained_metadata'] == 'ordinary-pair'
    assert not any(pair['a'] == right for pair in pairs)
    all_sources = {**sources, **runtime['derived_sources']}

    def actual_bytes(index):
        program = runtime['programs'][index]
        parts = [b'\n'.join(all_sources[part['source']]['text'].encode()[start:end]
                            for start, end in part['ranges']) for part in program['parts']]
        return len(program['text'].encode()) + sum(map(len, parts))

    assert all(pair['bytes'] == actual_bytes(pair['a']) + actual_bytes(pair['b']) for pair in pairs)
    assert pairs[0]['bytes'] > len(programs[left]['text'].encode()) + len(programs[right]['text'].encode())


def test_material_from_another_finder_retains_the_versioned_input_execution(tmp_path):
    from eviweave.execution_input_ports import attach_input_execution, execution_input_attachments

    programs, _, _, runtime = collected_runtime(tmp_path)
    attachments = execution_input_attachments(runtime)
    assert attachments
    for program, bound in zip(programs, runtime['programs'], strict=True):
        restored = attach_input_execution(program, attachments)
        assert restored == bound
        assert attach_input_execution(restored, attachments) == restored
