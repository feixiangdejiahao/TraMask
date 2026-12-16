"""Independent source-boundary checks; local AST/Node/Git only."""
import hashlib
import json
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.material_connection_search import material_roles
from eviweave.validation_materials import validation_candidates
from eviweave.validation_programs import recover_validation_programs, repository_test_programs


REASON = 'multiple_named_registration_bodies_not_separated'


def recover(raw, *, sources=None, discovery_sources=None):
    if sources is None:
        sources = {'entry': {'path': '/app/cases.js', 'raw': raw}}
    return repository_test_programs(sources, discovery_sources=discovery_sources)


def test_nonpure_unknown_multiple_bodies_remain_raw_and_outside_single_material_domain():
    raw = b'unknownFrame(()=>{operate();it("first",()=>verify(1));it("second",()=>verify(2));});'
    result = recover(raw)
    program, = result['programs']
    assert program['text'] == raw[:-1].decode()
    assert program['registration_status'] == 'unknown'
    boundary, = [row for row in program['unresolved_contexts'] if row['reason'] == REASON]
    assert [raw[slice(*child['range'])] for child in boundary['children']] == [
        b'it("first",()=>verify(1))', b'it("second",()=>verify(2))']
    assert boundary['owner']['range'] == program['body_range']
    assert result['unresolved'][0]['reason'] == REASON
    assert material_roles([program])['excluded'] == {0: REASON}


def test_unknown_oracle_with_multiple_named_stimuli_is_uncertain_and_preserved():
    raw = b'consumer(()=>{operate();it("first",()=>{});it("second",()=>{});});'
    result = recover(raw)
    program, = result['programs']
    assert program['text'] == raw[:-1].decode()
    assert material_roles([program])['excluded'] == {0: REASON}
    harness = ('let count=0;const seen=[];const operate=()=>seen.push("setup");'
               'const it=()=>count++;const consumer=body=>{body();'
               'if(count!==2)throw Error("lost oracle");seen.push("oracle");};')
    done = subprocess.run(['node', '-e', harness + program['text'] +
                           ';console.log(JSON.stringify(seen));'],
                          text=True, capture_output=True, check=True)
    assert json.loads(done.stdout) == ['setup', 'oracle']


@pytest.mark.parametrize('raw,kind', [
    (b'it("outer",()=>{consumer(()=>{it("first",()=>{});it("second",()=>{});});});',
     'repository_test'),
    (b'unknownFrame(()=>{operate();it("outer",()=>{consumer(()=>{it("one",()=>{});it("two",()=>{});});});});',
     'registration_unknown'),
    (b'unknownFrame(()=>{it("outer",()=>{consumer(()=>{it("one",()=>{});it("two",()=>{});});});});',
     'registration_unknown'),
])
def test_named_authored_body_owns_its_nested_registration_stimuli(raw, kind):
    program, = recover(raw)['programs']
    assert program['kind'] == kind
    assert material_roles([program])['excluded'] == {}
    assert not any(row['reason'] == REASON for row in program.get('unresolved_contexts', []))


@pytest.mark.parametrize('cross_file', [False, True])
def test_factory_excludes_conditional_raw_frame_and_keeps_leaf_unknown_qualification(cross_file):
    helper = (b'function register(){unknownFrame(()=>{it("first",()=>verify(1));'
              b'it("second",()=>verify(2));});}')
    if cross_file:
        sources = {'entry': {'path': '/app/cases.js', 'raw': b'import {register} from "./support";register();'},
                   'support': {'path': '/app/support.js', 'raw': b'export ' + helper}}
    else:
        sources = {'entry': {'path': '/app/cases.js', 'raw': helper + b'register();'}}
    result = recover(None, sources=sources, discovery_sources=['entry'])
    program, = result['programs']
    assert program['kind'] == 'registration_unknown'
    assert program['registration_status'] == 'unknown'
    cases = program['factory_registration']['cases']
    assert [case['name'] for case in cases] == ['first', 'second']
    assert all(case['registration_status'] == 'unknown' for case in cases)
    frames = [frame for case in cases for frame in case['unknown_registration_contexts']]
    assert len(frames) == 2 and frames[0] == frames[1]
    frame, = program['unknown_registration_contexts']
    assert frame == frames[0]
    raw = sources[frame['source']]['raw']
    assert raw[slice(*frame['range'])].startswith(b'unknownFrame(')
    assert frame['sha256'] == hashlib.sha256(raw).hexdigest()
    table_frame, = result['unknown_registration_contexts']
    assert frame == {k: v for k, v in table_frame.items() if k not in {'basis', 'registration_status'}}
    assert material_roles([program])['excluded'] == {0: REASON}
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error


def test_unknown_factory_one_named_body_stays_eligible_with_raw_frame_provenance():
    raw = b'function register(){unknownFrame(()=>{it("first",()=>verify(1));});}register();'
    program, = recover(raw)['programs']
    case, = program['factory_registration']['cases']
    assert case['name'] == 'first' and case['registration_status'] == 'unknown'
    assert program['registration_status'] == 'unknown'
    assert len(program['unknown_registration_contexts']) == 1
    assert material_roles([program])['excluded'] == {}


def test_known_factory_two_distinct_templates_is_also_an_unresolved_aggregate():
    raw = b'function register(){it("first",()=>verify(1));it("second",()=>verify(2));}register();'
    result = recover(raw)
    program, = result['programs']
    assert program['kind'] == 'repository_test'
    assert [case['name'] for case in program['factory_registration']['cases']] == ['first', 'second']
    assert program['text'] == raw[:-1].decode()
    assert material_roles([program])['excluded'] == {0: REASON}


def test_factory_nonpure_unknown_template_cannot_hide_its_multiple_named_bodies():
    raw = (b'function register(){unknownFrame(()=>{operate();it("first",()=>verify(1));'
           b'it("second",()=>verify(2));});}register();')
    programs = recover(raw)['programs']
    program, = [row for row in programs if 'factory_registration' in row]
    assert program['kind'] == 'registration_unknown'
    case, = program['factory_registration']['cases']
    assert case['template']['text'].startswith('unknownFrame(')
    boundary, = [row for row in program['unresolved_contexts'] if row['reason'] == REASON]
    assert [raw[slice(*ref['range'])] for ref in boundary['children']] == [
        b'it("first",()=>verify(1))', b'it("second",()=>verify(2))']
    assert material_roles(programs)['excluded'] == {index: REASON for index in range(len(programs))}


def test_factory_literal_rows_of_one_source_template_keep_the_named_body_boundary():
    raw = (b'function register(items){for(const item of items){it(item.name,()=>verify(item.input));}}'
           b'register([{name:"first",input:1},{name:"second",input:2}]);')
    program, = recover(raw)['programs']
    cases = program['factory_registration']['cases']
    assert [case['name'] for case in cases] == ['first', 'second']
    assert len({tuple(case['template']['range']) for case in cases}) == 1
    assert material_roles([program])['excluded'] == {}


@pytest.mark.parametrize('conditional,count', [(False, 2), (True, 2), (True, 1)])
def test_dynamic_factory_rows_preserve_template_boundary_and_conditional_status(conditional, count):
    registrations = 'it("first",()=>verify(item));'
    if count == 2:
        registrations += 'it("second",()=>verify(item));'
    loop = 'for(const item of items){' + registrations + '}'
    body = 'unknownFrame(()=>{' + loop + '});' if conditional else loop
    raw = ('function register(items){' + body + '}register(getRows());').encode()
    program, = recover(raw)['programs']
    factory = program['factory_registration']
    assert factory['cases'] == []
    assert len(factory['unresolved']) == count
    assert material_roles([program])['excluded'] == ({0: REASON} if count > 1 else {})
    if conditional:
        assert program['kind'] == 'registration_unknown'
        assert program['registration_status'] == 'unknown'
        assert len(program['unknown_registration_contexts']) == 1
        assert all(issue['unknown_registration_contexts'] for issue in factory['unresolved'])


@pytest.mark.parametrize('raw,kind,excluded', [
    (b'unknownFrame(()=>{operate();it("first",()=>verify(1));it("second",()=>verify(2));});',
     'registration_unknown', True),
    (b'it("outer",()=>{consumer(()=>{it("one",()=>{});it("two",()=>{});});});',
     'formal_test', False),
    (b'const values=[1,2];const result=values.map(value=>value*2);console.log(result);',
     'direct_script', False),
])
def test_agent_candidate_recovery_and_roles_keep_the_same_source_boundary(raw, kind, excluded):
    data = {'id': 'written', 'path': '/app/cases.js', 'raw': raw, 'initial': None,
            'kind': 'collected_version', 'creator': None, 'authored': True,
            'writes_code': False, 'consumed_actions': ['s1'], 'runner_actions': []}
    result = validation_candidates([data], [{'id': 's1', 'command': 'node /app/cases.js'}], {})
    candidate, = result['candidates']
    assert candidate['kind'] == kind and candidate['execution_actions'] == ['s1']
    recovered = recover_validation_programs([{'id': 'agent', **candidate}],
        {'written': {'path': data['path'], 'raw': raw}})
    program, = recovered['programs']
    assert program['kind'] == kind and program['execution_actions'] == ['s1']
    assert material_roles([program])['excluded'] == ({0: REASON} if excluded else {})
    if kind == 'registration_unknown':
        assert program['registration_status'] == 'unknown'
        assert program['text'] == raw[:-1].decode()
        assert len(program['unresolved_contexts'][0]['children']) == 2


def test_real_git_versions_keep_unknown_identity_hash_and_agent_metadata(tmp_path):
    def git(*args):
        return subprocess.run(['git', '-C', str(tmp_path), *args], capture_output=True, check=True).stdout
    git('init', '-q')
    versions = {}
    for value in (7, 8):
        raw = ('unknownFrame(()=>{const value=' + str(value) +
               ';it("chosen",()=>verify(value));it("sibling",()=>verify(99));});').encode()
        (tmp_path / 'cases.js').write_bytes(raw)
        git('add', 'cases.js')
        git('-c', 'user.name=review', '-c', 'user.email=review@example.invalid',
            'commit', '-qm', 'version ' + str(value))
        commit = git('rev-parse', 'HEAD').decode().strip()
        versions[commit] = {'path': '/app/cases.js', 'raw': git('show', commit + ':cases.js')}
    result = recover(None, sources=versions)
    chosen = [program for program in result['programs'] if program['name'] == 'chosen']
    assert len(chosen) == 2 and len({program['id'] for program in chosen}) == 2
    for program in chosen:
        original = versions[program['source']]
        assert program['sha256'] == hashlib.sha256(original['raw']).hexdigest()
        frame, = program['unknown_registration_contexts']
        assert frame['source'] == program['source'] and frame['sha256'] == program['sha256']
        assert 'verify(99)' not in program['text'] and program['parts'] == []
    authored = [{'id': sid, **original, 'initial': None, 'kind': 'collected_version',
                 'creator': None, 'authored': True, 'writes_code': False,
                 'consumed_actions': ['run'], 'runner_actions': []}
                for sid, original in versions.items()]
    candidates = validation_candidates(authored, [{'id': 'run', 'command': 'node /app/cases.js'}], {})['candidates']
    assert len(candidates) == 4
    for carrier in candidates:
        assert carrier['kind'] == 'registration_unknown'
        frame, = carrier['unknown_registration_contexts']
        assert frame['source'] == carrier['source']
        assert frame['sha256'] == hashlib.sha256(versions[carrier['source']]['raw']).hexdigest()
