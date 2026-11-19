import hashlib

import pytest

from eviweave.anchors import _parser
from eviweave.callback_source_relations import recover_callback_donors
from eviweave.test_units import discover


HOST = '''
function installGlobals(values) {
  for (let key in values) global[key] = values[key];
}
let observed;
beforeEach(() => {
  observed = spy();
  installGlobals({ State: { closed: true }, publish: observed });
});
it('checks a trace', () => {
  expect(observed).not.to.have.been.calledWith('result');
});
'''

DONOR = '''
function component() {
  function stopped() { return State.closed; }
  const handler = () => {
    if (stopped()) return;
    publish('result');
  };
  engine.register(handler);
}
'''


def source(text, path):
    return {'text': text, 'path': path, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def recover(host=HOST, donor=DONOR, *, selected=True, host_ranges=None):
    sources = {'host': source(host, '/app/check.js'), 'donor': source(donor, '/app/component.js')}
    ranges = host_ranges or [[0, len(host.encode())]]
    agent = {'id': 'original-agent', 'source': 'host', 'path': '/app/check.js',
             'ranges': ranges, 'body_range': ranges[-1], 'text': host}
    submitted = {'/app/component.js': sources['donor']['sha256']} if selected else {}
    return recover_callback_donors([agent], sources, submitted), sources


def test_registered_alias_recovers_exact_declaration_and_original_receipts():
    result, sources = recover(donor=DONOR.replace('engine.register(handler)',
                                                'const alias = handler; engine.register(alias)'))
    assert len(result['programs']) == len(result['connections']) == 1
    program, edge = result['programs'][0], result['connections'][0]
    assert program['kind'] == 'production_callback'
    assert program['agent_eligible'] is False
    assert edge['A'] == 'original-agent' and edge['B'] == program['id']
    assert program['body_range'] != [0, len(sources['donor']['text'].encode())]
    assert program['text'] == sources['donor']['text'].strip()
    for relation in edge['source_receipts']:
        assert relation['state'] == ['State', 'closed']
        assert relation['emitter'] == ['publish']
        assert relation['event'] == 'result'
        for role in ('registration', 'A_write', 'A_observation', 'B_guard', 'B_production'):
            for receipt in relation[role]:
                raw = sources[receipt['source']]['text'].encode()
                assert receipt['sha256'] == hashlib.sha256(raw).hexdigest()
                assert raw[slice(*receipt['range'])]
        assert relation['registration'][0]['interface'] == 'engine.register'


@pytest.mark.parametrize('replacement', [
    'function component(State) {',
    'function component() { const State = {closed: true};',
])
def test_shadowed_state_in_production_cannot_match_global_write(replacement):
    result, _ = recover(donor=DONOR.replace('function component() {', replacement))
    assert result['connections'] == []


def test_shadowed_native_global_and_unrelated_injection_helper_are_rejected():
    for host in [HOST.replace('function installGlobals(values)', 'function installGlobals(values, global)'),
                 HOST.replace('global[key] = values[key]', 'local[key] = values[key]'),
                 HOST.replace('values[key]', 'unrelated[key]'),
                 HOST.replace('global[key] = values[key]', 'global[other] = values[key]')]:
        assert recover(host=host)[0]['connections'] == []


def test_reassigned_copy_parameter_does_not_inject_the_original_call_argument():
    host = HOST.replace('for (let key in values)', 'values = {}; for (let key in values)')
    assert recover(host=host)[0]['connections'] == []


@pytest.mark.parametrize('overwrite', ['global.publish = other', '[global.publish] = [other]',
                                      'global.publish += other'])
def test_global_emitter_overwrite_disconnects_the_original_observer(overwrite):
    host = HOST.replace("expect(observed)", f"{overwrite}; expect(observed)")
    assert recover(host=host)[0]['connections'] == []


@pytest.mark.parametrize('donor', [
    DONOR.replace("publish('result')", "unrelated('result')"),
    DONOR.replace("publish('result')", "const irrelevant = 'result'; publish('other')"),
    DONOR.replace("if (stopped()) return;", "if (stopped()) audit();"),
    "function component() { engine.register(() => { if (State.closed) return; }); "
    "engine.other(() => publish('result')); }",
    "function component() { const unrelated = State.closed; "
    "engine.register(() => publish('result')); }",
    "function component() { function unused() { engine.register(() => { "
    "if (State.closed) return; publish('result'); }); } }",
    DONOR.replace('engine.register(handler)', 'handler()'),
])
def test_unrelated_literals_guards_and_unregistered_callbacks_do_not_create_edges(donor):
    assert recover(donor=donor)[0]['connections'] == []


def test_observation_must_target_the_injected_callable():
    assert recover(host=HOST.replace('expect(observed)', 'expect(other)'))[0]['connections'] == []
    assert recover(host=HOST.replace("calledWith('result')", "calledWith('other')"))[0]['connections'] == []


def test_const_spy_and_observation_alias_keep_their_identity():
    host = HOST.replace('let observed;', 'const observed = spy(); const alias = observed;')
    host = host.replace('  observed = spy();\n', '').replace('expect(observed)', 'expect(alias)')
    assert len(recover(host=host)[0]['connections']) == 1


def test_global_field_write_without_injection_helper():
    host = "let signal; beforeEach(() => { signal = spy(); global.publish = signal; " \
           "global.State = {closed: true}; }); it('trace', () => expect(signal).calledWith('result'));"
    assert len(recover(host=host)[0]['connections']) == 1
    host = host.replace('global.State = {closed: true}', 'let State = {closed: true}')
    assert recover(host=host)[0]['connections'] == []


def test_consistent_rename_has_no_framework_field_or_event_allowlist():
    host, donor = HOST, DONOR
    for before, after in [('State', 'RuntimeMode'), ('closed', 'suspended'), ('publish', 'announce'),
                          ('result', 'packet-ready'), ('handler', 'processNext'),
                          ('engine', 'arbitraryOwner'), ('register', 'attach')]:
        host, donor = host.replace(before, after), donor.replace(before, after)
    assert len(recover(host=host, donor=donor)[0]['connections']) == 1


def test_registered_constructor_owner_retains_callback_and_event_helper():
    donor = '''
function shouldStop() { return State.closed; }
function complete() { publish('result'); }
function irrelevant() { return 99; }
function component() {
  function Reporter() {
    const fn = function() { if (shouldStop()) { complete(); return; } };
    this.finished = fn;
  }
  const owner = new Reporter();
  engine.accept(owner);
}
'''
    result, _ = recover(donor=donor)
    assert len(result['connections']) == 1
    program = result['programs'][0]
    assert 'function shouldStop()' in program['text']
    assert 'function complete()' in program['text']
    assert 'function irrelevant()' not in program['text']
    relation = result['connections'][0]['source_receipts'][0]
    assert relation['registration'][-1]['member'] == 'this.finished'
    assert len(relation['B_production']) == 2
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error


def test_registration_helper_must_be_called_and_mutable_dependency_is_retained():
    donor = '''
let trace;
function component() {
  function register() {
    engine.accept(() => { if (State.closed) return; trace = 1; publish('result'); });
  }
  register();
}
'''
    result, _ = recover(donor=donor)
    assert len(result['connections']) == 1
    assert 'let trace;' in result['programs'][0]['text']


@pytest.mark.parametrize('overwrite', [
    'this.done = () => {};',
    "this['done'] = () => {};",
    'this.done += other;',
    '[this.done] = [other];',
])
def test_overwritten_reporter_member_is_not_the_registered_callback(overwrite):
    donor = '''function component() {
      function Reporter() {
        this.done = () => { if (State.closed) return; publish('result'); };
        OVERWRITE
      }
      engine.accept(new Reporter());
    }'''.replace('OVERWRITE', overwrite)
    assert recover(donor=donor)[0]['connections'] == []


@pytest.mark.parametrize('overwrite', [
    'owner.done = () => {};',
    "owner['done'] = () => {};",
    'const alias = owner; alias.done = () => {};',
    '[owner.done] = [other];',
])
def test_instance_override_disconnects_a_constructor_callback(overwrite):
    donor = '''function component() {
      function Reporter() {
        this.done = () => { if (State.closed) return; publish('result'); };
      }
      const owner = new Reporter();
      OVERWRITE
      engine.accept(owner);
    }'''.replace('OVERWRITE', overwrite)
    assert recover(donor=donor)[0]['connections'] == []


@pytest.mark.parametrize('assignment', ['alias = other', 'alias += other', 'alias++', '++alias',
                                       '[alias] = [other]', '({handler: alias} = {handler: other})',
                                       '({alias} = {alias: other})'])
def test_reassigned_callback_alias_is_not_assumed_to_keep_its_target(assignment):
    donor = DONOR.replace('engine.register(handler)', f'let alias = handler; {assignment}; engine.register(alias)')
    assert recover(donor=donor)[0]['connections'] == []


def test_reassigned_observer_is_not_the_function_previously_injected():
    host = HOST.replace("expect(observed)", "observed = spy(); expect(observed)")
    assert recover(host=host)[0]['connections'] == []
    host = HOST.replace('  observed = spy();\n', '')
    host = host.replace("expect(observed)", "observed = spy(); expect(observed)")
    assert recover(host=host)[0]['connections'] == []


def test_imported_state_is_not_global_and_imported_dependency_is_retained():
    assert recover(donor="import { State } from './state';\n" + DONOR)[0]['connections'] == []
    donor = "import { observe as record } from './trace';\n" + DONOR.replace(
        "publish('result');", "publish('result'); record();")
    result, _ = recover(donor=donor)
    assert "import { observe as record } from './trace';" in result['programs'][0]['text']


def test_shorthand_object_reference_keeps_its_lexical_provider():
    donor = 'const marker = 1;\n' + DONOR.replace("publish('result');", "publish('result'); audit({marker});")
    assert 'const marker = 1;' in recover(donor=donor)[0]['programs'][0]['text']


def test_only_selected_source_version_can_become_donor():
    assert recover(selected=False)[0]['programs'] == []
    sources = {'host': source(HOST, '/app/check.js'),
               'old': source(DONOR, '/app/component.js'),
               'new': source(DONOR.replace('State.closed', 'State.unrelated'), '/app/component.js')}
    agent = {'id': 'a', 'source': 'host', 'path': '/app/check.js',
             'ranges': [[0, len(HOST.encode())]], 'body_range': [0, len(HOST.encode())]}
    result = recover_callback_donors([agent], sources, {'/app/component.js': sources['new']['sha256']})
    assert result['connections'] == []


def test_repeated_identical_source_versions_choose_one_concrete_source():
    sources = {'host': source(HOST, '/app/check.js'),
               'first': source(DONOR, '/app/component.js'),
               'second': source(DONOR, '/app/component.js')}
    agent = {'id': 'a', 'source': 'host', 'path': '/app/check.js',
             'ranges': [[0, len(HOST.encode())]], 'body_range': [0, len(HOST.encode())]}
    result = recover_callback_donors([agent], sources, {'/app/component.js': sources['first']['sha256']})
    assert len(result['programs']) == len(result['connections']) == 1
    assert result['programs'][0]['source'] == 'first'
    assert result['programs'][0]['support_sources'] == ['first']


def test_parse_failure_is_preserved_and_does_not_supply_a_donor():
    result, _ = recover(donor='function invalid( {')
    assert result['programs'] == []
    assert result['unresolved'][0]['source'] == 'donor'
    assert result['unresolved'][0]['reason'] == 'source_parse_error'
    assert result['unresolved'][0]['ranges']


def test_agent_ranges_exclude_unselected_state_writes():
    begin = HOST.index("it('checks")
    result, _ = recover(host_ranges=[[begin, len(HOST.encode())]])
    assert result['connections'] == []


def test_uncalled_agent_helper_does_not_supply_a_global_write():
    host = HOST.replace('State: { closed: true }, ', '')
    host += '\nfunction unused() { global.State = {closed: true}; }\n'
    assert recover(host=host)[0]['connections'] == []


def test_reassigning_a_local_value_alias_is_not_a_global_state_write():
    host = HOST.replace('State: { closed: true }, ', '')
    host += '\nlet closed = State.closed; closed = true;\n'
    assert recover(host=host)[0]['connections'] == []


@pytest.mark.parametrize('broken', ['function', 'function() {', 'const = 3;', 'import {'])
def test_incomplete_source_is_reported_before_binding_analysis(broken):
    result, _ = recover(donor=broken)
    assert result['unresolved'][0]['reason'] == 'source_parse_error'


def test_imported_component_can_supply_the_guarded_event_observed_by_a():
    result, _ = recover(host="const mine = require('./component');\n" + HOST)
    assert len(result['connections']) == 1


def test_spy_read_directly_from_the_injected_property():
    host = """beforeEach(() => { global.State = { closed: true }; global.publish = spy(); });
              it('checks a trace', () => { expect(global.publish).toHaveBeenCalledWith('result'); });"""
    assert len(recover(host=host)[0]['connections']) == 1
    assert not recover(host=host.replace('expect(global.publish)', 'expect(global.unrelated)'))[0]['connections']


def test_injected_ambient_spy_keeps_its_alias_and_a_shadowed_global_does_not_match():
    host = """beforeEach(() => { global.State = { closed: true }; global.publish = spyFromRunner; });
              it('checks', () => { expect(spyFromRunner).calledWith('result'); });"""
    assert len(recover(host=host)[0]['connections']) == 1
    shadow = host.replace("() => { expect(spyFromRunner)", "(global) => { expect(global.publish)")
    assert not recover(host=shadow)[0]['connections']


def test_callback_revision_uses_exact_named_setup_and_only_with_an_observed_alternative():
    body = "it('trace',()=>{expect(global.publish).calledWith('result');});"
    writes = "global.State.closed=false; global.State.closed=mode;"
    hook = "beforeEach(()=>{" + writes + " global.publish=kit.fn();});"
    outer = "describe('outer',()=>{\n" + hook + "\n" + body + "\n});"
    imported = "import {mock as kit} from 'node:test';"
    agents, sources = [], {'donor': source(DONOR, '/app/component.js')}
    versions = {'late': "const mode=false;\n" + outer + "\n" + imported,
                'early': imported + "\nconst mode=false;\n" + outer,
                'other_state': imported + "\nconst mode=true;\n" + outer,
                'reversed': imported + "\nconst mode=false;\n" + outer.replace(
                    writes, "global.State.closed=mode; global.State.closed=false;"),
                'other_suite': outer.replace("'outer'", "'different'"),
                'ambiguous': imported + "\nconst mode=false;\n" + outer + "\n" + outer}
    for name, raw in versions.items():
        path = '/app/check.mjs'
        sources[name] = source(raw, path)
        units = discover(path, raw.encode())
        unit = units['units'][0]
        agents.append({'id': name, 'source': name, **sources[name], 'kind': 'formal_test',
                       'name': unit['name'], 'body_range': units['ranges'][unit['id']],
                       'ranges': [[0, raw.rindex(outer) - 1 if name == 'ambiguous' else len(raw)]],
                       'execution_refs': [name + ':1']})
    statuses, queried = {}, set()

    def outcome(agent, suite, test, hooks):
        assert (suite, test) == (('outer',), 'trace')
        assert hooks == [[3, 3]] if agent['id'] == 'late' else hooks == [[4, 4]]
        queried.add(agent['id'])
        return statuses.get(agent['id'])

    def edges(group):
        result = recover_callback_donors(group, sources, {'/app/component.js': sources['donor']['sha256']},
                                         setup_outcome=outcome)
        return {r['A'] for r in result['connections']}, result['unresolved']

    assert edges(agents[:1])[0] == {'late'} and not queried
    statuses.update(late='observed', early='observed')
    assert edges(agents)[0] == set(versions)
    assert queried == {'late', 'early'}
    statuses.update(late='setup_failed', early=None)
    assert edges(agents)[0] == set(versions)
    statuses.update(late=None, early='observed')
    assert edges(agents)[0] == set(versions)
    statuses.update(late='setup_failed')
    kept, excluded = edges(agents)
    assert kept == set(versions) - {'late'}
    assert [(r['A'], r['observed_alternatives'], r['execution_refs']) for r in excluded] == [
        ('late', ['early'], ['late:1'])]
