"""The public search keeps source parsing and recorded execution ports separate."""
import gzip
import hashlib
import json
import os
import subprocess

import pytest
from test_eviweave_source_recovery import recorded_example

from eviweave.anchors import _parser
from eviweave.execution_input_ports import execution_input_materials
from eviweave.material_io import read_material_programs
from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.uniform_material_selection import rank_uniform_materials
from eviweave.validation_programs import recover_validation_programs


def read(path):
    with gzip.open(path, 'rt') as stream:
        return json.load(stream)


def input_material(identity, path, text, execution):
    source = {'path': path, 'text': text,
              'sha256': hashlib.sha256(text.encode()).hexdigest(), 'origin': {'kind': 'probe'}}
    program = {'id': identity, 'source': identity, 'path': path, 'text': text,
        'sha256': source['sha256'], 'name': '<validation-input>', 'kind': 'validation_input',
        'ranges': [[0, len(text.encode())]], 'body_range': [0, len(text.encode())],
        'execution_refs': [execution], 'carrier_ids': [], 'parts': [], 'support_sources': [identity]}
    return program, source


def recorded_execution(reference, program, binary_sha):
    filename = program['path'].rsplit('/', 1)[1]
    return {'repository_linked': True, 'build_execution': False,
        'argv': ['./checker', filename], 'cwd': '/app', 'action': reference,
        'executable_version': {'path': '/app/checker', 'sha256': binary_sha},
        'executable_producer': 'build-' + binary_sha,
        'executable_producer_root': 'build-' + binary_sha, 'producer_repository_sources': [],
        'input_bindings': [{'source': program['source'], 'sha256': program['sha256'],
            'argument_bindings': [{'argv_index': 1, 'argument': filename, 'value': filename}]}]}


def test_equal_input_text_keeps_distinct_recorded_consumer_domains():
    sources, executions, materials = {}, {}, []
    for identity, path, text, version in [
        ('a1', '/app/a.payload', 'first input', '1'),
        ('a2', '/app/a.payload', 'first input', '2'),
        ('b', '/app/b.payload', 'second input', '2'),
    ]:
        reference = identity + '-run'
        program, source = input_material(identity, path, text, reference)
        sources[identity] = source
        executions[reference] = recorded_execution(reference, program, version * 64)
        materials.append(program)
    result = search_program_pairs(materials[:2], materials[2:], budget=2,
        selection='uniform_relations', guidance=public_guidance('', ''),
        source_effects=source_footprints(sources, ''),
        parameter_relations=source_parameter_model('', '', sources), sources=sources,
        submitted_sha={}, observed_executions=executions)
    assert result['summary']['connected_AB_domain'] == 1
    assert any(row['A'] == 'a2' and row['B'] == 'b' for row in result['candidates'])
    assert not result['deferred_exact_text_copies']


@pytest.mark.parametrize('selection_cost', ['unit', 'source_bytes'])
def test_execution_attachments_count_for_unary_ties_and_zero_addition_pairs(selection_cost):
    large, large_source = input_material('a-large', '/app/input.payload', 'payload', 'run-large')
    small, small_source = input_material('z-small', '/app/input.payload', 'payload', 'run-small')
    support = '中文 template\n'.encode()
    large['parts'] = [{'source': 'support', 'ranges': [[0, 6], [7, len(support)]]}]
    large['support_sources'].append('support')
    sources = {'a-large': large_source, 'z-small': small_source,
        'support': {'path': '/app/support.txt', 'text': support.decode(),
            'sha256': hashlib.sha256(support).hexdigest(), 'origin': {'kind': 'probe'}}}
    executions = {reference: recorded_execution(reference, program, '1' * 64)
                  for reference, program in [('run-large', large), ('run-small', small)]}
    runtime = execution_input_materials([large, small], executions, sources)
    result = rank_uniform_materials(runtime['programs'], [0, 1], runtime['candidate_pairs'],
        runtime['projection'], budget=1, relation_unit='context_pair', selection_cost=selection_cost)
    choice, = result['choices']
    assert choice['a'] == 1 and choice['b'] is None
    all_sources = {**sources, **runtime['derived_sources']}
    material = runtime['programs'][1]
    actual = len(material['text'].encode()) + sum(len(b'\n'.join(
        all_sources[part['source']]['text'].encode()[start:end] for start, end in part['ranges']))
        for part in material['parts'])
    assert choice['bytes'] == actual > len(material['text'].encode())
    if selection_cost == 'source_bytes':
        assert choice['source_bytes'] == actual
    assert result['summary']['zero_addition_AB'] == 2


def test_consumer_dependencies_require_the_executable_producer_source_version():
    texts = {'test': 'package p\nimport "testing"\nfunc TestRead(t *testing.T){helper()}\n',
             'new-helper': 'package p\nfunc helper(){println("new version")}\n'}
    sources = {identity: {'path': '/app/' + name, 'text': texts[identity],
        'sha256': hashlib.sha256(texts[identity].encode()).hexdigest(), 'origin': {'kind': 'probe'}}
        for identity, name in [('test', 'consumer_test.go'), ('new-helper', 'helper.go')]}
    node, = [node for node in _parser('.go').parse(texts['test'].encode()).root_node.named_children
             if node.type == 'function_declaration']
    formal = recover_validation_programs([{'id': 'test', 'source': 'test', 'name': 'TestRead',
        'start': node.start_byte, 'end': node.end_byte, 'kind': 'repository_test',
        'execution_actions': []}], {identity: {'path': row['path'], 'raw': row['text'].encode()}
                                  for identity, row in sources.items()})['programs']
    assert formal[0]['parts'][0]['source'] == 'new-helper'
    program, source = input_material('input', '/app/input.payload', 'input', 'run')
    sources['input'] = source
    execution = {**recorded_execution('run', program, '1' * 64),
        'argv': ['./checker', '-test.run=^TestRead$'],
        'producer_repository_sources': ['test', 'old-helper']}
    unaligned = execution_input_materials([program, *formal], {'run': execution}, sources)
    assert [part['source'] for part in unaligned['programs'][0]['parts']
            if part['kind'] == 'execution_consumer'] == ['test']
    assert 'new-helper' not in unaligned['programs'][0]['support_sources']
    assert any(row['reason'] == 'consumer_dependency_not_bound_to_executable_source'
               and row['source'] == 'new-helper' for row in unaligned['unresolved'])
    aligned = execution_input_materials([program, *formal],
        {'run': {**execution, 'producer_repository_sources': ['test', 'new-helper']}}, sources)
    assert {part['source'] for part in aligned['programs'][0]['parts']
            if part['kind'] == 'execution_consumer'} == {'test', 'new-helper'}


def test_public_search_connects_real_inputs_without_parsing_execution_json(tmp_path):
    target, _ = recorded_example(tmp_path)
    programs = {p['path']: p for p in read_material_programs(target)[0]}
    left, right = (programs['/app/' + name] for name in ('fixture_a.go', 'fixture_b.go'))
    sources = read(target / 'sources.json.gz')
    result = search_program_pairs([left], [right], budget=1, selection='uniform_relations',
        guidance=public_guidance('', ''), source_effects=source_footprints(sources, ''),
        parameter_relations=source_parameter_model('', '', sources), sources=sources,
        submitted_sha={}, observed_executions=read(target / 'observed_executions.json.gz'))
    choice, = result['candidates']
    assert choice['A'] == left['id'] and choice['B'] == right['id']
    assert any(link['api'].startswith('recorded-file-consumer:') for link in choice['connections'])
    profiles = {p['program']: p for p in result['program_profiles']}
    assert not profiles[left['id']]['operations']
    recovered = {p['id']: p for p in result['programs']}
    assert recovered[left['id']]['text'] == left['text']
    assert any(part['kind'] == 'recorded_execution' for part in recovered[left['id']]['parts'])
    assert result['execution_inputs']['derived_sources']


def test_real_named_go_consumer_brings_its_exact_test_scaffold(tmp_path):
    source = '''package consumer
import ("os"; "testing")
func TestRead(t *testing.T) { t.Run("case", func(t *testing.T) {
    got, err := os.ReadFile("input.payload")
    if err != nil || string(got) != "retained input" { t.Fatal(string(got), err) }
}) }
func TestOther(t *testing.T) { t.Fatal("unselected") }
'''
    (tmp_path / 'go.mod').write_text('module example.org/consumer\ngo 1.22\n')
    (tmp_path / 'consumer_test.go').write_text(source)
    (tmp_path / 'input.payload').write_text('retained input')
    subprocess.run(['go', 'test', '-c', '-o', 'suite.test'], cwd=tmp_path, check=True,
                   capture_output=True, env={**os.environ, 'GOTOOLCHAIN': 'local'})
    argv = ['./suite.test', '-test.run=^TestRead$/case']
    completed = subprocess.run(argv, cwd=tmp_path, check=True, capture_output=True, text=True)
    assert 'PASS' in completed.stdout
    sources = {name: {'path': '/app/' + name, 'text': text,
                     'sha256': hashlib.sha256(text.encode()).hexdigest(), 'origin': {'kind': 'test'}}
               for name, text in [('consumer_test.go', source), ('input.payload', 'retained input')]}
    carriers = []
    for node in _parser('.go').parse(source.encode()).root_node.named_children:
        if node.type == 'function_declaration':
            name = node.child_by_field_name('name').text.decode()
            carriers.append({'id': name, 'source': 'consumer_test.go', 'name': name,
                'start': node.start_byte, 'end': node.end_byte,
                'kind': 'repository_test', 'execution_actions': []})
    formal = recover_validation_programs(carriers, {sid: {'path': row['path'],
        'raw': row['text'].encode()} for sid, row in sources.items()})['programs']
    input_program = {'id': 'input', 'source': 'input.payload', 'path': '/app/input.payload',
        'sha256': sources['input.payload']['sha256'], 'name': '<validation-input>',
        'text': 'retained input', 'ranges': [[0, 14]], 'body_range': [0, 14],
        'kind': 'validation_input', 'execution_refs': ['run'],
        'carrier_ids': [], 'parts': [], 'support_sources': ['input.payload']}
    executable = {'path': '/app/suite.test',
                  'sha256': hashlib.sha256((tmp_path / 'suite.test').read_bytes()).hexdigest()}
    execution = {'repository_linked': True, 'build_execution': False,
        'argv': argv, 'cwd': '/app', 'action': 'local-run', 'executable_version': executable,
        'executable_producer': 'local-build', 'executable_producer_root': 'local-build',
        'producer_repository_sources': ['consumer_test.go'],
        'input_bindings': [{'source': 'input.payload', 'sha256': input_program['sha256'],
                            'argument_bindings': []}]}
    result = execution_input_materials([input_program, *formal], {'run': execution}, sources)
    attachment, = [part for part in result['programs'][0]['parts'] if part['kind'] == 'execution_consumer']
    raw = source.encode()
    body = b'\n'.join(raw[a:b] for a, b in attachment['ranges']).decode()
    assert 'func TestRead' in body and 'os.ReadFile("input.payload")' in body
    assert 'func TestOther' not in body
    row, = next(iter(result['projection']['programs'][0].values()))
    receipt, = row['receipt']['consumer_units']
    assert receipt['basis'] == 'go_test_selector_and_executable_producer_source'

    # The public entry attaches producer-bound potential context by default;
    # direct receipt-only callers above remain an explicit material ablation.
    public = search_program_pairs([input_program], formal, budget=1,
        selection='uniform_relations', guidance=public_guidance('', ''),
        source_effects=source_footprints(sources, ''),
        parameter_relations=source_parameter_model('', '', sources), sources=sources,
        submitted_sha={}, observed_executions={'run': execution})
    contexts = public['execution_inputs']['consumer_source_contexts']
    context_id, = contexts
    material = next(p for p in public['programs'] if p['id'] == input_program['id'])
    assert material['consumer_source_contexts'] == [context_id]
    assert all(material[key] == input_program[key] for key in ('source', 'sha256', 'text', 'ranges'))
    parts = [p for p in material['parts'] if p['kind'] == 'execution_consumer_source_context']
    assert parts and all(p['source_context'] == context_id for p in parts)
    assert all(p['source'] in execution['producer_repository_sources']
               and not p['dynamic_execution_claim'] for p in parts)
    context_text = '\n'.join(sources[p['source']]['text'].encode()[start:end].decode()
        for p in contexts[context_id]['parts'] for start, end in p['ranges'])
    assert 'func TestRead' in context_text and 'func TestOther' not in context_text
    assert contexts[context_id]['context_only'] and not contexts[context_id]['dynamic_execution_claim']
    assert all('text' not in p for p in contexts[context_id]['parts'])

    stale = execution_input_materials([input_program, *formal],
        {'run': {**execution, 'producer_repository_sources': ['different-source-version']}}, sources)
    assert not any(part['kind'] == 'execution_consumer' for part in stale['programs'][0]['parts'])
    assert stale['unresolved'][0]['reason'] == 'consumer_test_source_not_recovered'

    # A retained test unit cannot align distinct executable versions. The
    # second version is an identity probe, not a claimed second execution.
    other_text = 'another input version'
    other_source = {**sources['input.payload'], 'text': other_text,
        'sha256': hashlib.sha256(other_text.encode()).hexdigest()}
    other_input = {**input_program, 'id': 'other-input', 'source': 'other-input.payload',
        'sha256': other_source['sha256'], 'text': other_text,
        'ranges': [[0, len(other_text)]], 'body_range': [0, len(other_text)],
        'execution_refs': ['other-run'], 'support_sources': ['other-input.payload']}
    other_version = {**executable, 'sha256': hashlib.sha256(b'another executable version').hexdigest()}
    other_execution = {**execution, 'action': 'other-run', 'executable_version': other_version,
        'input_bindings': [{'source': other_input['source'], 'sha256': other_input['sha256'],
                            'argument_bindings': []}]}
    unaligned = execution_input_materials([input_program, other_input, *formal],
        {'run': execution, 'other-run': other_execution},
        {**sources, other_input['source']: other_source})
    assert not unaligned['candidate_pairs']
    for index, version in enumerate((executable, other_version)):
        row, = next(iter(unaligned['projection']['programs'][index].values()))
        assert row['receipt']['operation_receipt']['consumer'] == (version['path'], version['sha256'])
        assert row['receipt']['consumer_units']
    assert any(row['reason'] == 'consumer_version_alignment_not_established'
               for row in unaligned['unresolved'])
