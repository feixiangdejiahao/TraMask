import json
import shutil
import subprocess

import pytest

from eviweave.anchors import _parser, js_test_registration
from eviweave.validation_programs import repository_test_programs


def execute(source, harness):
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    result = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify(seen));'],
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize('frame', [
    'unknownFrame(()=>{BODY});',
    'const items=[1,2];items.map(n=>{BODY});',
    'unknownFrame(()=>{unknownFrame(()=>{BODY});});',
])
def test_conditional_unknown_child_keeps_scaffold_setup_and_selected_behavior(frame):
    raw = frame.replace('BODY', 'const value=makeValue();beforeEach(()=>verify("hook"));'
                        'it("chosen",()=>{verify(value);verify("second assertion");});'
                        'it("sibling",()=>verify(99));').encode()
    result = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw}})
    chosen, sibling = result['programs']
    assert chosen['name'] == 'chosen' and sibling['name'] == 'sibling'
    assert all(p['kind'] == 'registration_unknown' and p['registration_status'] == 'unknown'
               for p in result['programs'])
    assert result['unknown_registration_contexts']
    assert chosen['unknown_registration_contexts']
    assert 'verify(99)' not in chosen['text']
    assert 'second assertion' in chosen['text'] and 'beforeEach' in chosen['text']
    assert 'makeValue' in chosen['text']
    assert not _parser('.js').parse(chosen['text'].encode()).root_node.has_error
    for frame in chosen['unknown_registration_contexts']:
        assert frame in [{k: v for k, v in receipt.items()
                          if k not in {'basis', 'registration_status'}}
                         for receipt in result['unknown_registration_contexts']]
        assert raw[frame['range'][0]:frame['range'][1]].startswith((b'unknownFrame(', b'items.map('))
    harness = ('const seen=[],hooks=[];const verify=x=>seen.push(x);'
               'const makeValue=()=>{seen.push("provider");return 7;};'
               'const beforeEach=body=>hooks.push(body);const unknownFrame=body=>body();'
               'const it=(name,body)=>{if(name==="chosen"){hooks.slice(-1).forEach(h=>h());body();}};')
    assert execute(chosen['text'], harness) == execute(raw.decode(), harness)


def test_imported_helper_parts_do_not_carry_the_other_test_body():
    raw = (b'import {helper} from "./support";unknownFrame(()=>{'
           b'it("chosen",()=>verify(helper()));it("sibling",()=>verify(99));});')
    result = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw},
        'helper': {'path': '/app/support.js', 'raw': b'export const helper=()=>7;'}}, discovery_sources=['s'])
    chosen = result['programs'][0]
    part, = chosen['parts']
    assert part['source'] == 'helper'
    assert b'\n'.join(b'export const helper=()=>7;'[a:b] for a, b in part['ranges']) == b'const helper=()=>7;'
    assert 'verify(99)' not in chosen['text']
    assert {edge['declaration']['source'] for edge in chosen['helper_dependencies']} == {'helper'}


@pytest.mark.parametrize('body', [
    'operate();it("first",()=>verify(1));it("second",()=>verify(2));',
    'const unused=operate();it("first",()=>verify(1));it("second",()=>verify(2));',
    'class C{static value=operate();}it("first",()=>verify(1));it("second",()=>verify(2));',
    'return it("first",()=>verify(1));',
])
def test_unknown_own_behavior_is_never_split(body):
    raw = ('unknownFrame(()=>{' + body + '});').encode()
    result = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw}})
    program, = result['programs']
    assert program['kind'] == 'registration_unknown'
    assert program['text'] == raw[:-1].decode()
    assert result['unknown_registration_contexts'] == []


def test_authored_outer_owns_oracle_even_when_its_callback_is_pure():
    raw = (b'it("outer",()=>{consumer(()=>{it("illegal",()=>verify(99));});});')
    result = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw}})
    program, = result['programs']
    assert program['name'] == 'outer' and program['kind'] == 'repository_test'
    assert program['text'] == raw[:-1].decode()
    assert result['unknown_registration_contexts'] == []
    harness = ('const seen=[];let active=false;const verify=x=>seen.push(x);'
               'const it=(name,body)=>{if(active)throw Error("nested");active=true;body();active=false;};'
               'const consumer=body=>{let threw=false;try{body();}catch(e){threw=true;}'
               'if(!threw)throw Error("lost oracle");seen.push("oracle");};')
    assert execute(program['text'], harness) == execute(raw.decode(), harness) == ['oracle']


def test_top_level_unknown_oracle_retains_oracle_and_unknown_qualification():
    raw = b'consumer(()=>{it("chosen",()=>verify(1));it("other",()=>verify(2));});'
    programs = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw}})['programs']
    chosen = programs[0]
    assert chosen['kind'] == 'registration_unknown'
    assert chosen['registration_status'] == 'unknown'
    assert 'consumer(' in chosen['text'] and 'verify(2)' not in chosen['text']
    harness = ('const seen=[];const verify=x=>seen.push(x);'
               'const it=()=>{throw Error("registration oracle stimulus");};'
               'const consumer=body=>{let threw=false;try{body();}catch(e){threw=true;}'
               'if(!threw)throw Error("lost oracle");seen.push("oracle");};')
    assert execute(chosen['text'], harness) == execute(raw.decode(), harness) == ['oracle']


def test_unknown_caller_can_still_require_siblings_so_execution_remains_unproved():
    raw = b'consumer(()=>{it("chosen",()=>{});it("other",()=>{});});'
    chosen = repository_test_programs({'s': {'path': '/app/cases.js', 'raw': raw}})['programs'][0]
    assert chosen['registration_status'] == 'unknown'
    harness = ('const seen=[];let count=0;const it=()=>count++;'
               'const consumer=body=>{body();if(count!==2)throw Error("two registrations required");};')
    def observe(source):
        return execute('try{' + source + ';seen.push("passed");}'
                       'catch(error){seen.push(error.message);}', harness)
    assert observe(raw.decode()) == ['passed']
    assert observe(chosen['text']) == ['two registrations required']
