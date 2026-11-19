"""Input source templates keep B facts while recorded consumers own A roots."""
import copy
import hashlib

from eviweave.execution_input_ports import execution_input_materials, merge_execution_input_projection
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile, search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_adapter_roots import reanchor_external_relations
from eviweave.source_parameter_relations import source_parameter_model
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
import eviweave.uniform_search as uniform

from test_eviweave_execution_input_search import input_material, recorded_execution


def project(programs, guidance, mode):
    profiles = [program_profile(program, collect_material_facts=True) for program in programs]
    prepared = uniform.prepare_port_sources(programs, profiles, guidance,
                                            validation_input_roots=mode)
    return profiles, prepared, project_material_ports(programs, profiles, guidance,
        prepared=prepared, fact_port_binding='source')


def test_static_input_templates_keep_ports_and_profiles_without_any_source_root():
    program, _ = input_material('input', '/app/source.py',
        'target(provider({"enabled": True}), "--watch")\n', 'read')
    guidance = public_guidance('The `target` operation accepts `enabled` and --watch.', '')
    original = copy.deepcopy(program)
    profiles, ordinary, control = project([program], guidance, 'internal')
    new_profiles, prepared, layered = project([program], guidance, 'consumer')
    assert uniform.prepare_port_sources([program], new_profiles, guidance) == prepared
    assert program == original and profiles == new_profiles
    assert any(row['targets'] for rows in control['programs'][0].values() for row in rows)
    targets = {target for rows in control['programs'][0].values() for row in rows for target in row['targets']}
    assert {'target', ('public_field', 'enabled'), ('public_option', '--watch')} <= targets
    assert ordinary[0]['operations'].keys() == prepared[0]['operations'].keys()
    assert not any(entry['target_bridges'] for entries in prepared[0]['operations'].values()
                   for entry in entries)
    for api, rows in layered['programs'][0].items():
        for before, after in zip(control['programs'][0][api], rows, strict=True):
            assert before['ports'] == after['ports']
            assert before['receipt']['operation_ranges'] == after['receipt']['operation_ranges']
            assert not after['targets'] and not after['target_bindings']
            assert after['receipt']['source_role'] == 'static_input_program_template'


def test_actual_consumer_merge_survives_source_root_suppression_and_unknown_is_retained():
    program, source = input_material('input', '/app/source.py', 'target(2)\n', 'read')
    unknown, unknown_source = input_material('unknown', '/app/unknown.py', 'target(3)\n', 'unknown-read')
    programs = [program, unknown]
    executions = {'read': recorded_execution('read', program, '1' * 64),
                  'unknown-read': {**recorded_execution('unknown-read', unknown, '2' * 64),
                                   'repository_linked': False}}
    runtime = execution_input_materials(programs, executions, {'input': source, 'unknown': unknown_source})
    runtime_before = copy.deepcopy(runtime)
    _, _, source_projection = project(programs, public_guidance('Use `target`.', ''), 'consumer')
    result = merge_execution_input_projection(source_projection, runtime['projection'])
    actual = [row for rows in result['programs'][0].values() for row in rows if row['targets']]
    assert actual and all(row['api'].startswith('recorded-file-consumer:') for row in actual)
    assert runtime == runtime_before
    assert len(result['programs']) == 2
    assert result['programs'][1]['target'][0]['ports']
    assert not result['programs'][1]['target'][0]['targets']


def test_input_template_still_supplies_a_different_host_operation():
    donor, _ = input_material('template', '/app/input.py', 'target({"enabled": False})\n', 'read')
    host, _ = input_material('host', '/app/host.py', 'target({"enabled": True})\n', 'host-read')
    host['kind'] = 'direct_script'
    programs = [host, donor]
    _, _, projection = project(programs, public_guidance('Use `target`.', ''), 'consumer')
    ranked = rank_uniform_materials(programs, [0], [{'a': 0, 'b': 1, 'common': ['target'],
        'bytes': sum(len(program['text'].encode()) for program in programs)}],
        projection, relation_unit='context_pair', budget=1, reuse_supplement=False)
    choice, = ranked['choices']
    assert choice['a'] == 0 and choice['b'] == 1
    assert projection['programs'][0]['target'][0]['targets']
    assert not projection['programs'][1]['target'][0]['targets']


def test_fixed_input_native_template_cannot_borrow_the_counterpart_target():
    fixed, _ = input_material('fixed', '/app/input.py', 'target({"enabled": False})\n', 'read')
    counterpart, _ = input_material('counterpart', '/app/probe.py',
        'target({"enabled": True})\n', 'probe-read')
    counterpart['kind'] = 'direct_script'
    programs = [fixed, counterpart]
    _, _, projection = project(programs, public_guidance('Use `target`.', ''), 'consumer')
    before = copy.deepcopy(projection)
    ranked = rank_uniform_materials(programs, [0], [{'a': 0, 'b': 1, 'common': ['target'],
        'bytes': sum(len(program['text'].encode()) for program in programs)}],
        projection, relation_unit='context_pair', budget=1, reuse_supplement=False)
    assert ranked['choices'] == []
    assert projection == before
    assert projection['programs'][0]['target'][0]['ports']
    assert projection['programs'][1]['target'][0]['targets']


def test_fixed_input_actual_checker_port_still_supplies_combinations():
    first, first_source = input_material('first', '/app/a.py', 'target(2)\n', 'first-read')
    second, second_source = input_material('second', '/app/b.py', 'target(3)\n', 'second-read')
    programs = [first, second]
    executions = {identity: recorded_execution(identity, program, '1' * 64)
                  for identity, program in [('first-read', first), ('second-read', second)]}
    runtime = execution_input_materials(programs, executions,
        {'first': first_source, 'second': second_source})
    _, _, projection = project(programs, public_guidance('Use `target`.', ''), 'consumer')
    merged = merge_execution_input_projection(projection, runtime['projection'])
    ranked = rank_uniform_materials(runtime['programs'], [0], runtime['candidate_pairs'], merged,
        relation_unit='context_pair', budget=1, reuse_supplement=False)
    choice, = ranked['choices']
    assert choice['a'] == 0 and choice['b'] == 1
    assert all(row['api'].startswith('recorded-file-consumer:')
               for rows in merged['programs'][0].values() for row in rows if row['targets'])


def test_external_source_reanchor_cannot_restore_an_input_internal_root(monkeypatch):
    program, source = input_material('input', '/app/input.py',
        'from library import target\ntarget(2)\n', 'read')
    text = 'def target(value):\n    return value\n'
    library = {'path': '/app/library.py', 'text': text,
               'sha256': hashlib.sha256(text.encode()).hexdigest()}
    sources = {'input': source, 'library': library}
    captured = {}
    original_prepare, original_rank = uniform.prepare_port_sources, uniform.rank_uniform_materials

    def prepare(*args, **kwargs):
        return original_prepare(*args, **kwargs, validation_input_roots='consumer')

    def rank(programs, agents, pairs, projection, **kwargs):
        captured.update(programs=programs, pairs=pairs, projection=projection,
                        pair_relations=kwargs['pair_relations'])
        return original_rank(programs, agents, pairs, projection, **kwargs)

    monkeypatch.setattr(uniform, 'prepare_port_sources', prepare)
    monkeypatch.setattr(uniform, 'rank_uniform_materials', rank)
    issue = 'Use `target`.'
    result = search_program_pairs([program], [], selection='uniform_relations', budget=1,
        guidance=public_guidance(issue, ''), source_effects=source_footprints(sources, ''),
        parameter_relations=source_parameter_model(issue, '', sources), sources=sources,
        submitted_sha={row['path']: row['sha256'] for row in sources.values()})
    captured['analyses'] = result['program_profiles']
    rooted = reanchor_external_relations(**captured)
    assert not result['source_declaration_relations']['python']['connections']
    assert not captured['pair_relations']
    assert not rooted['pair_relations']
