import copy
import hashlib

import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import search_program_pairs
from eviweave.rust_footprints import source_footprints
from eviweave.source_adapter_roots import actual_agent_root_view, reanchor_external_relations
from eviweave.source_parameter_relations import source_parameter_model
import eviweave.uniform_search as uniform


def source(path, text):
    return {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def capture(monkeypatch, body, issue, *, path='/audit/probe.py', files=None):
    """Observe the real search inputs without replacing any computed result."""
    agent = {'id': 'agent', 'source': 'agent', **source(path, body), 'name': 'probe',
             'ranges': [[0, len(body.encode())]], 'body_range': [0, len(body.encode())],
             'kind': 'direct_script', 'carrier_ids': ['agent'], 'execution_actions': [],
             'parts': [], 'support_sources': ['agent']}
    sources = {'agent': agent, **{path: source(path, text) for path, text in (files or {
        '/audit/library.py': 'def telemetry(value):\n    return value\n'
                             'def report(value):\n    return value\n'
                             'def launch(value):\n    return value\n'
                             'def render(value):\n    return value\n'}).items()}}
    captured = {}
    original = uniform.rank_uniform_materials

    def inspect(programs, agents, pairs, projection, **kwargs):
        captured.update(programs=programs, pairs=pairs, projection=projection,
                        pair_relations=kwargs['pair_relations'])
        return original(programs, agents, pairs, projection, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(uniform, 'rank_uniform_materials', inspect)
        result = search_program_pairs([agent], [], selection='uniform_relations', budget=10,
            guidance=public_guidance(issue, ''), source_effects=source_footprints(sources, ''),
            parameter_relations=source_parameter_model(issue, '', sources), sources=sources,
            submitted_sha={entry['path']: entry['sha256'] for entry in sources.values()})
    captured['analyses'] = result['program_profiles']
    return captured


def targets(result):
    return {(row['target'], row['port']) for rows in result['pair_relations'].values() for row in rows}


def test_unrelated_definition_has_no_root_even_beside_a_public_operation(monkeypatch):
    captured = capture(monkeypatch, 'from library import telemetry\ntelemetry(1)\ntask_target(2)\n',
                       'Only `task_target` is requested.')
    before = copy.deepcopy(captured)
    result = reanchor_external_relations(**captured)
    assert not targets(result)
    assert result['unrooted']
    assert result['unrooted'][0]['relation']['receipt']['api'] == 'library.telemetry'
    assert captured == before


@pytest.mark.parametrize('body,issue,expected', [
    ('from library import telemetry\nvalue=telemetry(1)\npublic_consumer(value)\n',
     'Only `public_consumer` is requested.', ('public_consumer', 'arg0')),
    ('from library import report\nvalue=public_target(1)\nreport(value)\n',
     'Only `public_target` is requested.', ('public_target', 'result')),
])
def test_definition_source_follows_public_input_and_result_consumers(monkeypatch, body, issue, expected):
    result = reanchor_external_relations(**capture(monkeypatch, body, issue))
    assert expected in targets(result)
    assert all(row['root_association']['anchors'] for rows in result['pair_relations'].values() for row in rows)


@pytest.mark.parametrize('body,local_hops', [
    ('def connect(value):\n    return public_target(value)\n', 0),
    ('def connect(value):\n    def helper():\n        return public_target(value)\n'
     '    return helper()\n', 1),
])
def test_forward_wrapper_path_proves_public_association_without_third_material(monkeypatch, body, local_hops):
    captured = capture(monkeypatch, 'from bridge import connect\nconnect(1)\n',
                       'Only `public_target` is requested.', files={
                           '/audit/bridge.py': 'from library import public_target\n' + body,
                           '/audit/library.py': 'def public_target(value):\n    return value\n'})
    result = reanchor_external_relations(**captured)
    assert ('library.public_target', 'invocation') in targets(result)
    rows = [row for rows in result['pair_relations'].values() for row in rows]
    anchors = [anchor for row in rows for anchor in row['root_association']['anchors']]
    background = [anchor for anchor in anchors if anchor['material_scope'] == 'background_forward_call']
    assert len(background) == 1
    assert len(background[0]['callable_path']) == local_hops
    assert background[0]['basis'] == 'existing_projected_operation_root'
    assert background[0]['root_port'] is None
    assert all(program['parts'] == [] for program in captured['programs'])


def test_actual_agent_root_view_separates_direct_demand_from_forward_definition(monkeypatch):
    direct = capture(monkeypatch, 'from library import telemetry\npublic_consumer(telemetry(1))\n',
                     'Only `public_consumer` is requested.')
    rooted = reanchor_external_relations(**direct)
    kept, unscored = actual_agent_root_view(rooted['pair_relations'], direct['programs'], direct['pairs'])
    assert kept and not unscored
    assert {anchor['program'] for rows in kept.values() for row in rows
            for anchor in row['root_association']['anchors']} == {'agent'}

    forwarded = capture(monkeypatch, 'from bridge import connect\nconnect(1)\n',
        'Only `public_target` is requested.', files={
            '/audit/bridge.py': 'from library import public_target\ndef connect(value):\n    return public_target(value)\n',
            '/audit/library.py': 'def public_target(value):\n    return value\n'})
    rooted = reanchor_external_relations(**forwarded)
    before = copy.deepcopy(rooted)
    kept, unscored = actual_agent_root_view(rooted['pair_relations'], forwarded['programs'], forwarded['pairs'])
    assert not kept and unscored
    assert rooted == before
    assert all(row['reason'] == 'source_path_has_no_actual_A_root' for row in unscored)


def test_public_option_cannot_move_between_occurrences_of_one_profile(monkeypatch):
    captured = capture(monkeypatch,
        "from library import launch\nlaunch('plain')\nlaunch('--watch')\n", 'Support --watch.')
    launch, = captured['projection']['programs'][0]['library.launch']
    assert len(launch['receipt']['operation_ranges']) == 2
    assert ('public_option', '--watch') in launch['targets']
    result = reanchor_external_relations(**captured)
    assert not targets(result)
    relation, = result['unrooted']
    span = relation['relation']['receipt']['call_range']
    assert captured['programs'][0]['text'][slice(*span)] == "launch('plain')"
    assert any(row['target'] == ('public_option', '--watch') and tuple(row['range']) == tuple(span)
               for row in result['unowned_targets'])
    retained = reanchor_external_relations(**capture(monkeypatch,
        "from library import launch\nlaunch('--watch')\nlaunch('plain')\n", 'Support --watch.'))
    assert (('public_option', '--watch'), 'arg0') in targets(retained)


def test_public_field_keeps_only_its_occurrence_owned_definition_source(monkeypatch):
    body = ("from library import render\nfirst={'tracks':'one'}\nrender(first)\n"
            "second={'tracks':'two'}\nrender(second)\n")
    captured = capture(monkeypatch, body, 'Support `tracks`.')
    render, = captured['projection']['programs'][0]['library.render']
    assert len(render['receipt']['operation_ranges']) == 2
    assert len(render['receipt']['public_field_sources']) == 2
    result = reanchor_external_relations(**captured)
    assert (('public_field', 'tracks'), 'arg0') in targets(result)
    anchors = [anchor for rows in result['pair_relations'].values() for row in rows
               for anchor in row['root_association']['anchors']]
    owned = [anchor['source_receipt'] for anchor in anchors if anchor['basis'] == 'owned_public_field']
    assert owned
    assert {body[slice(*receipt['range'])] for receipt in owned} == {"'tracks':'one'"}
    assert all(receipt['range'][1] < body.index('render(first)') for receipt in owned)


def test_go_caller_path_inherits_a_public_consumer_without_creating_a_new_root(monkeypatch):
    body = 'package p\nfunc TestProbe() { publicConsumer(makeInput()) }\n'
    files = {'/audit/library.go': 'package p\nfunc makeInput() int { return 1 }\n'
             'func publicConsumer(value int) {}\n'
             'func wrapper() { publicConsumer(makeInput()) }\n'}
    unrelated = reanchor_external_relations(**capture(monkeypatch, body,
        'Only `task_target` is requested.', path='/audit/probe_test.go', files=files))
    assert not targets(unrelated)
    assert unrelated['unrooted']
    connected = reanchor_external_relations(**capture(monkeypatch, body,
        'Only `publicConsumer` is requested.', path='/audit/probe_test.go', files=files))
    assert ('publicConsumer', 'arg0') in targets(connected)
    assert all(target == 'publicConsumer' for target, _ in targets(connected))


def test_callback_context_needs_a_public_path_not_just_a_global_name(monkeypatch):
    body = '''function install(values) { for (let key in values) global[key]=values[key]; }
let observed;
beforeEach(() => { observed=spy(); install({State:{closed:true}, publish:observed}); });
it('trace', () => { expect(observed).calledWith('result'); });
'''
    files = {'/audit/component.js': '''function component() {
  const handler=()=>{if (State.closed) return; publish('result');};
  engine.register(handler);
}
'''}
    unrelated = reanchor_external_relations(**capture(monkeypatch, body,
        'Only `task_target` is requested.', path='/audit/probe.js', files=files))
    assert not targets(unrelated)
    assert unrelated['unrooted']
    connected = reanchor_external_relations(**capture(monkeypatch, body,
        'Only `register` is requested.', path='/audit/probe.js', files=files))
    assert ('register', 'receiver') in targets(connected)
    assert not any(isinstance(target, tuple) and target[0] == 'global_object'
                   for target, _ in targets(connected))
