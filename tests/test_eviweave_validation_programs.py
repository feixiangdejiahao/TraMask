import json
import shutil
import subprocess

import pytest

from eviweave.validation_programs import recover_validation_programs
from eviweave.anchors import _parser


def test_unknown_callback_consumer_retains_unknown_children_and_raw_frame_provenance():
    from eviweave.test_units import discover
    raw = (b'import {grouping} from "suite-tools";\n'
           b'grouping(() => { it("first", () => verify(1)); '
           b'grouping(() => { it("second", () => verify(2)); }); });\n')
    units = discover('/app/test/sample.test.ts', raw)
    assert units['status'] == 'parsed'
    assert [unit['name'] for unit in units['units']] == ['first', 'second']
    assert units['unknown_units'] == []
    assert all(unit['registration_status'] == 'unknown' for unit in units['units'])
    outer, inner = units['unknown_contexts']
    start, end = outer['range']
    assert raw[start:end] == raw[raw.index(b'grouping(()'):raw.rindex(b';')]
    assert units['units'][1]['unknown_registration_contexts'] == [outer['range'], inner['range']]


def test_suite_array_predicate_is_not_a_test_registration_factory():
    from eviweave.anchors import js_test_registration
    from eviweave.validation_programs import repository_test_programs
    raw = (b'function update(suite) {\n'
           b' if (suite.tasks.length && suite.tasks.every((i) => i.mode !== "run")) {\n'
           b'  suite.mode = "skip";\n' b' }\n' b'}\n')
    root = _parser('.js').parse(raw).root_node
    todo = [root]
    while todo:
        node = todo.pop()
        if node.type == 'call_expression':
            assert js_test_registration(raw, node) is None
        todo.extend(node.named_children)
    result = repository_test_programs({'s': {'path': '/app/runner/chunk-tasks.js', 'raw': raw}})
    program, = result['programs']
    assert program['kind'] == 'registration_unknown'
    assert program['registration_status'] == 'unknown'
    assert 'suite.tasks.every' in program['text']


def test_unnamed_node_test_and_skip_keep_their_callback_registration():
    from eviweave.anchors import js_test_registration
    raw = b'import test from "node:test"; test(() => {}); test.skip(() => {});'
    todo = [_parser('.js').parse(raw).root_node]
    registrations = []
    while todo:
        node = todo.pop()
        if node.type == 'call_expression':
            registrations.append(js_test_registration(raw, node))
        todo.extend(node.named_children)
    assert registrations == ['test', 'test']


@pytest.mark.parametrize('expression,expected', [
    ('suite.tasks.every(/* comment */ (i) => i.mode !== "run")', None),
    ('suite.tasks.map((i) => i.name, () => {})', None),
    ('suite.todos.map((i) => i.name)', None),
    ('test.todoItems.map((i) => i.name)', None),
    ('test. skip(() => {})', 'test'),
    ('test./* comment */skip(() => {})', 'test'),
    ('test.serial("chosen", t => t.pass())', 'test'),
    ('describe.each([1])("row", (n) => verify(n))', 'describe'),
    ('describe.each<number>([1])("row", (n) => verify(n))', 'describe'),
    ('describe.each`n\\n${1}`("row", (n) => verify(n))', 'describe'),
])
def test_registration_uses_callee_members_and_real_argument_slots(expression, expected):
    from eviweave.anchors import js_test_registration
    raw = expression.encode()
    root = _parser('.ts').parse(raw).root_node
    assert not root.has_error
    call = root.named_children[0].named_children[0]
    assert js_test_registration(raw, call) == expected


def test_parameterized_suite_registered_in_if_condition_preserves_its_table():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'if (describe.each([true])("suite %s", (flag) => {\n'
           b' it("case", () => verify(flag));\n'
           b'})) { unrelated(); }\n')
    result = repository_test_programs({'s': {'path': '/app/conditional.test.js', 'raw': raw}})
    program, = result['programs']
    assert program['name'] == 'suite %s > case'
    assert 'describe.each([true])' in program['text']
    assert 'verify(flag)' in program['text']
    assert 'unrelated' not in program['text']
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error


@pytest.mark.parametrize('enabled,alternative,in_if', [
    (False, False, True), (True, False, True),
    (False, True, True), (True, True, True),
    (False, False, False),
])
def test_conditional_registration_preserves_which_branch_registers(enabled, alternative, in_if):
    from eviweave.validation_programs import repository_test_programs
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    registration = 'describe.each([1])("suite", (mode) => {it("chosen", () => verify(mode));})'
    expression = (f'enabled ? null : {registration}' if alternative else
                  f'enabled ? {registration} : null')
    statement = f'if ({expression}) {{ unrelated(); }}' if in_if else expression + ';'
    source = f'const enabled={str(enabled).lower()}; {statement}'
    program, = repository_test_programs({'s': {
        'path': '/app/conditional.test.js', 'raw': source.encode()}})['programs']
    # A tiny executable registration harness checks JavaScript evaluation;
    # neither branch is treated as having executed merely because it parses.
    harness = ('const seen=[]; const verify=x=>seen.push(x);'
               'const it=(name,body)=>body();'
               'const describe={each:rows=>(name,body)=>rows.forEach(body)};')
    def observed(code):
        result = subprocess.run([node, '-e', harness + code + ';console.log(JSON.stringify(seen));'],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    assert observed(program['text']) == observed(source) == ([1] if enabled != alternative else [])
    assert 'unrelated' not in program['text']


def test_custom_named_registration_does_not_require_a_modifier_catalog():
    from eviweave.validation_programs import repository_test_programs
    raw = b'it.futureMode("chosen", () => verify(3));'
    program, = repository_test_programs({'s': {'path': '/app/custom.test.js', 'raw': raw}})['programs']
    assert program['kind'] == 'repository_test'
    assert program['name'] == 'chosen'
    assert program['body_range'] == [0, len(raw) - 1]


def test_ambiguous_dynamic_name_and_array_callback_remain_unknown_material():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'const title = "chosen"; const suite = {tasks: []};\n'
           b'test.futureMode(title, () => verify(1));\n'
           b'suite.tasks.map(callback, () => {});')
    result = repository_test_programs({'s': {'path': '/app/ambiguous.test.js', 'raw': raw}})
    assert len(result['programs']) == 2
    assert all(p['kind'] == 'registration_unknown' and p['registration_status'] == 'unknown'
               for p in result['programs'])
    assert 'const title = "chosen"' in result['programs'][0]['text']
    assert 'suite.tasks.map' in result['programs'][1]['text']
    assert all(p['body_range'][0] < p['body_range'][1] for p in result['programs'])


@pytest.mark.parametrize('container', ['test.bundle', 'it.withEnvironment(resource)'])
def test_container_keeps_namespace_setup_and_one_leaf_per_program(container):
    from eviweave.validation_programs import repository_test_programs
    root = 'it' if container.startswith('it.') else 'test'
    parameter = root if root == 'it' else ''
    raw = (f'{container}("group", ({parameter}) => {{\n'
           f' {root}.settings({{mode:"serial"}});\n'
           f' {root}("chosen", () => verify(1));\n'
           f' {root}("other", () => verify(2));\n'
           '});').encode()
    result = repository_test_programs({'s': {'path': '/app/context.test.js', 'raw': raw}})
    assert len(result['programs']) == 2
    chosen = next(p for p in result['programs'] if p['name'] == 'chosen')
    assert chosen['kind'] == 'repository_test'
    assert container in chosen['text'] and '.settings({mode:"serial"})' in chosen['text']
    assert 'verify(1)' in chosen['text'] and 'verify(2)' not in chosen['text']
    assert not _parser('.js').parse(chosen['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[]; let mode; const resource={};'
               'const verify=x=>seen.push([mode,x]);'
               'const test=(name,body)=>body(); const it=test;'
               'test.settings=options=>mode=options.mode;'
               'test.bundle=(name,body)=>body();'
               'test.withEnvironment=resource=>(name,body)=>body(test);')
    executed = subprocess.run([node, '-e', harness + chosen['text'] + ';console.log(JSON.stringify(seen));'],
                              capture_output=True, text=True, check=True)
    assert json.loads(executed.stdout) == [['serial', 1]]


def test_callback_array_frame_remains_unknown_without_a_registration_namespace_binding():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'const suite={tasks:[1,2]}; suite.tasks.map(n => {\n'
           b' it("chosen", () => verify(n)); it("other", () => verify(0));\n});')
    programs = repository_test_programs({'s': {'path': '/app/cases.test.js', 'raw': raw}})['programs']
    assert [program['name'] for program in programs] == ['chosen', 'other']
    for program in programs:
        assert program['kind'] == 'registration_unknown'
        assert program['registration_status'] == 'unknown'
        assert 'suite.tasks.map(n =>' in program['text']
        assert not _parser('.js').parse(program['text'].encode()).root_node.has_error
    assert 'verify(n)' in programs[0]['text'] and 'verify(0)' not in programs[0]['text']
    assert 'verify(0)' in programs[1]['text'] and 'verify(n)' not in programs[1]['text']


def test_setup_namespace_uses_binding_identity_and_uncalled_function_is_not_a_container():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'describe("group", () => {\n'
           b' {const test=unrelated; test.settings("wrong");}\n'
           b' test("chosen", () => verify(1));\n});\n'
           b'test.futureMode("outer", () => {\n'
           b' function unused() { test("not registered", () => verify(2)); }\n'
           b' verify(3);\n});')
    programs = repository_test_programs({'s': {'path': '/app/bindings.test.js', 'raw': raw}})['programs']
    assert [p['name'] for p in programs] == ['group > chosen', 'outer']
    assert 'wrong' not in programs[0]['text']
    assert 'verify(3)' in programs[1]['text']


@pytest.mark.parametrize('body', [
    'operate(); test("inner", () => verify(2));',
    'const unused = operate(); test("inner", () => verify(2));',
    'const result = operate(); verify(result); describe("nested", () => {test("inner", () => verify(2));});',
    'return test("inner", () => verify(2));',
])
def test_authored_outer_behavior_is_not_replaced_by_nested_registrations(body):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test("outer", () => {' + body + '});').encode()
    program, = repository_test_programs({'s': {'path': '/app/outer.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer'
    assert raw[program['body_range'][0]:program['body_range'][1]].decode() in program['text']
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const observed=[],registered=[];const operate=()=>{observed.push("operation");return 1;};'
               'const verify=x=>observed.push(x);const test=(name,body)=>{registered.push(name);return body();};'
               'const describe=(name,body)=>body();')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({observed,registered}));'],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)
    assert execute(program['text']) == execute(raw.decode())


@pytest.mark.parametrize('declaration', [
    'const unused = {[operate()](){}};',
    'const unused = {get [operate()](){return 1;}};',
    'const unused = {set [operate()](value){}};',
    'const unused = {async [operate()](){}};',
    'const unused = {*[operate()](){}};',
    'const unused = {async *[operate()](){}};',
    'const {missing} = {[operate()](){}};',
    'const unused = {[class {static {operate();}}](){}};',
    'const unused = {...{get value(){operate();return 1;}}};',
    'const unused = ""+{toString(){operate();return "value";}};',
    'const unused = 0+{valueOf(){operate();return 1;}};',
    'const unused = `${{toString(){operate();return "value";}}}`;',
    'const unused = ""+{[Symbol.toPrimitive]:()=>{operate();return "value";}};',
    'const {value} = {get value(){operate();return 1;}};',
    'const {value=1} = {get value(){operate();return undefined;}};',
    'const [value] = {[Symbol.iterator](){operate();return [1][Symbol.iterator]();}};',
    'const [value] = {[Symbol.iterator]:function*(){operate();yield 1;}};',
    'const unused = [...{[Symbol.iterator]:function*(){operate();yield 1;}}];',
    'const unused = 0 instanceof {[Symbol.hasInstance](value){operate();return true;}};',
    'const unused = {[operate()]:0};',
    'const {missing=operate()} = {};',
])
def test_unused_initializer_evaluation_stays_with_the_authored_outer(declaration):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test("outer",()=>{' + declaration + 'test("inner",()=>verify(2));});').encode()
    assert not _parser('.js').parse(raw).root_node.has_error
    program, = repository_test_programs({'s': {'path': '/app/initializer.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer' and declaration in program['text']
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[],registered=[];const operate=()=>{seen.push("operation");return "key";};'
               'const verify=x=>seen.push(x);const test=(name,body)=>{registered.push(name);return body();};')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({seen,registered}));'],
                              text=True, capture_output=True, check=True)
        return json.loads(done.stdout)
    assert execute(program['text']) == execute(raw.decode()) == {
        'seen': ['operation', 2], 'registered': ['outer', 'inner']}


@pytest.mark.parametrize('declaration', [
    'let unused;',
    'const unused=1;',
    'const unused="value";',
    'const unused=true;const never=false;const missing=null;',
    'const unused=`value`;',
    'const unused=(null);',
    'const unused=[1,"value",true,null,{},[]];',
    'const unused={value:[1,{nested:"value"}]};',
    'const unused=function(value=operate()){operate();};',
    'const unused=function*(value=operate()){operate();};',
    'const unused=(value=operate())=>operate();',
    'const unused={run(value=operate()){operate();}};',
    'const unused={get run(){operate();}};',
    'const unused={set run(value){operate();}};',
    'const unused={async run(value=operate()){operate();},*iterate(value=operate()){operate();}};',
    'const unused=class {value=operate();constructor(value=operate()){operate();}run(value=operate()){operate();}};',
    'class Unused {value=operate();constructor(value=operate()){operate();}run(value=operate()){operate();}}',
    'const unused=[{run(){operate();}},()=>operate(),class {run(){operate();}}];',
])
def test_inert_unused_values_still_allow_a_pure_namespace_group(declaration):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test.bundle("group",()=>{' + declaration +
           'test("chosen",()=>verify(2));test("other",()=>verify(99));});').encode()
    assert not _parser('.js').parse(raw).root_node.has_error
    programs = repository_test_programs({'s': {'path': '/app/inert.test.js', 'raw': raw}})['programs']
    assert [program['name'] for program in programs] == ['chosen', 'other']
    chosen = programs[0]
    assert 'verify(99)' not in chosen['text']
    assert not _parser('.js').parse(chosen['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[];const operate=()=>seen.push("unexpected operation");const verify=x=>seen.push(x);'
               'const test=(name,body)=>{if(name==="chosen")body();};test.bundle=(name,body)=>body();')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify(seen));'],
                              text=True, capture_output=True, check=True)
        return json.loads(done.stdout)
    assert execute(chosen['text']) == execute(raw.decode()) == [2]


def test_nested_registration_is_a_stimulus_owned_by_the_outer_oracle():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'test("outer", () => {expect(() => {test("illegal", () => verify(99));})'
           b'.toThrowErrorMatchingInlineSnapshot("cannot nest");});')
    program, = repository_test_programs({'s': {'path': '/app/oracle.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer'
    assert '.toThrowErrorMatchingInlineSnapshot("cannot nest")' in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const observed=[],registered=[];let active=false;const verify=x=>observed.push(x);'
               'const test=(name,body)=>{if(active)throw Error("cannot nest");registered.push(name);'
               'active=true;try{return body();}finally{active=false;}};'
               'const expect=body=>({toThrowErrorMatchingInlineSnapshot(message){'
               'let actual;try{body();}catch(error){actual=error.message;}'
               'if(actual!==message)throw Error("lost oracle");observed.push("oracle");}});')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({observed,registered}));'],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)
    assert execute(program['text']) == execute(raw.decode()) == {'observed': ['oracle'], 'registered': ['outer']}


def test_async_step_keeps_its_authored_parent_operation_and_carrier():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'test("outer", async () => {await page.goto("url");'
           b'await test.step("part", async () => {verify(page.ready);});});')
    program, = repository_test_programs({'s': {'path': '/app/steps.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer' and 'await page.goto("url")' in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const observed=[],registered=[],steps=[],pending=[];'
               'const page={ready:false,async goto(){this.ready=true;}};const verify=x=>observed.push(x);'
               'const test=(name,body)=>{registered.push(name);pending.push(body());};'
               'test.step=async(name,body)=>{steps.push(name);await body();};')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source +
                              ';Promise.all(pending).then(()=>console.log(JSON.stringify({observed,registered,steps})));'],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)
    assert execute(program['text']) == execute(raw.decode()) == {
        'observed': [True], 'registered': ['outer'], 'steps': ['part']}


@pytest.mark.parametrize('container', ['describe', 'test.bundle', 'it.withEnvironment(resource)'])
def test_pure_group_still_projects_one_leaf_and_lexical_setup(container):
    from eviweave.validation_programs import repository_test_programs
    parameter = 'it' if container != 'describe' else ''
    raw = (f'{container}("group", ({parameter}) => {{const value=makeValue();'
           'beforeEach(()=>verify("hook"));it.settings({value});'
           'if(enabled){it("chosen",()=>verify(value));it("other",()=>verify(99));}});').encode()
    programs = repository_test_programs({'s': {'path': '/app/group.test.js', 'raw': raw}})['programs']
    assert len(programs) == 2
    chosen = next(p for p in programs if p['name'].endswith('chosen'))
    assert 'makeValue()' in chosen['text'] and 'it.settings({value})' in chosen['text']
    assert 'beforeEach' in chosen['text'] and 'if(enabled)' in chosen['text']
    assert 'verify(99)' not in chosen['text']
    assert not _parser('.js').parse(chosen['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const observed=[],hooks=[];let mode;const resource={},enabled=true;'
               'const verify=x=>observed.push(x);const makeValue=()=>{observed.push("provider");return 7;};'
               'const beforeEach=body=>hooks.push(body);'
               'const it=(name,body)=>{if(name==="chosen"){hooks.forEach(hook=>hook());body();}};'
               'const test=it;it.settings=options=>mode=options.value;'
               'const describe=(name,body)=>body();test.bundle=(name,body)=>body(it);'
               'it.withEnvironment=resource=>(name,body)=>body(it);')
    def execute(source):
        done = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({observed,mode}));'],
                              capture_output=True, text=True, check=True)
        return json.loads(done.stdout)
    assert execute(chosen['text']) == execute(raw.decode()) == {'observed': ['provider', 'hook', 7], 'mode': 7}


@pytest.mark.parametrize('source', [
    'test("outer", () => test("inner", () => verify(1)));',
    'test.custom(title, () => {operate();test("inner", () => verify(1));});',
])
def test_returned_registration_or_unknown_owner_does_not_promote_an_inner_test(source):
    from eviweave.validation_programs import repository_test_programs
    program, = repository_test_programs({'s': {'path': '/app/return.test.js', 'raw': source.encode()}})['programs']
    assert program['name'] != 'inner'
    assert 'test("inner"' in program['text']
    assert program['kind'] == ('registration_unknown' if 'title' in source else 'repository_test')


@pytest.mark.parametrize('declaration', [
    'class Trap { static value=operate(); }',
    'class Trap extends operate() {}',
    'class Trap { static { operate(); } }',
    'class Trap { [operate()]() {} }',
    'const Trap=class { static value=operate(); };',
    'const Trap=class extends operate() {};',
    'const Trap=class { static { operate(); } };',
    'const Trap=class { [operate()]() {} };',
    'class Trap { [key]() {} }',
    'const Trap=class { [key]() {} };',
    'class Trap { static value=values.value; }',
    'const Trap=class { static value=values.value; };',
])
def test_class_definition_time_evaluation_stays_with_the_authored_outer(declaration):
    from eviweave.validation_programs import repository_test_programs
    raw = ('const key={toString(){operate();return "key";}};'
           'const values={get value(){operate();return 1;}};'
           'test("outer",()=>{' + declaration + 'test("inner",()=>verify(2));});').encode()
    program, = repository_test_programs({'s': {'path': '/app/class.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer' and declaration in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[],registered=[];const operate=()=>{seen.push("operation");return class Base{};};'
               'const verify=x=>seen.push(x);const test=(name,body)=>{registered.push(name);return body();};')
    def execute(source):
        result = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({seen,registered}));'],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    assert execute(program['text']) == execute(raw.decode()) == {
        'seen': ['operation', 2], 'registered': ['outer', 'inner']}


@pytest.mark.parametrize('declaration', [
    'class Helper { value=operate(); get(){return this.value;} }',
    'const Helper=class { value=operate(); get(){return this.value;} };',
    'class Helper { static deferred(){operate();} get(){return 7;} }',
    'const Helper=class { static deferred(){operate();} get(){return 7;} };',
])
def test_deferred_class_bodies_still_allow_a_pure_namespace_group(declaration):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test.bundle("group",()=>{' + declaration +
           'test("chosen",()=>verify(new Helper().get()));test("other",()=>verify(99));});').encode()
    programs = repository_test_programs({'s': {'path': '/app/helper.test.js', 'raw': raw}})['programs']
    assert [p['name'] for p in programs] == ['chosen', 'other']
    chosen = programs[0]
    assert declaration in chosen['text'] and 'verify(99)' not in chosen['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[];const operate=()=>{seen.push("instance");return 7;};const verify=x=>seen.push(x);'
               'const test=(name,body)=>{if(name==="chosen")body();};test.bundle=(name,body)=>body();')
    def execute(source):
        result = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify(seen));'],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    assert execute(chosen['text']) == execute(raw.decode())


@pytest.mark.parametrize('declaration', [
    '@decorate class Trap {}',
    'class Trap { @decorate value=1; }',
    'class Trap { @decorate method(){} }',
])
def test_parsed_class_decorators_are_definition_time_source(declaration):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test("outer",()=>{' + declaration + 'test("inner",()=>verify(2));});').encode()
    assert not _parser('.ts').parse(raw).root_node.has_error
    program, = repository_test_programs({'s': {'path': '/app/decorators.test.ts', 'raw': raw}})['programs']
    assert program['name'] == 'outer' and declaration in program['text']


@pytest.mark.parametrize('consumer', ['assert.throws', 'assertThrows', 'consumer'])
def test_callback_oracle_is_not_a_transparent_registration_namespace(consumer):
    from eviweave.validation_programs import repository_test_programs
    raw = ('test("outer",()=>{' + consumer + '(()=>{test("illegal",()=>verify(99));});});').encode()
    program, = repository_test_programs({'s': {'path': '/app/oracle.test.js', 'raw': raw}})['programs']
    assert program['name'] == 'outer'
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[],registered=[];let active=false;const verify=x=>seen.push(x);'
               'const test=(name,body)=>{if(active)throw Error("cannot nest");registered.push(name);'
               'active=true;try{body();}finally{active=false;}};'
               'const consumer=body=>{let threw=false;try{body();}catch(error){threw=true;}'
               'if(!threw)throw Error("lost oracle");seen.push("oracle");};'
               'const assertThrows=consumer;const assert={throws:consumer};')
    def execute(source):
        result = subprocess.run([node, '-e', harness + source + ';console.log(JSON.stringify({seen,registered}));'],
                                capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    assert execute(program['text']) == execute(raw.decode()) == {'seen': ['oracle'], 'registered': ['outer']}


def test_cross_namespace_consumer_is_complete_unknown_material():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'otherLayer("group",()=>{const value=makeValue();'
           b'test("chosen",()=>verify(value));test("sibling",()=>verify(99));});')
    result = repository_test_programs({'s': {'path': '/app/consumer.test.js', 'raw': raw}})
    assert [program['name'] for program in result['programs']] == ['chosen', 'sibling']
    assert len(result['unknown_registration_contexts']) == 1
    chosen, sibling = result['programs']
    assert chosen['kind'] == sibling['kind'] == 'registration_unknown'
    assert chosen['registration_status'] == sibling['registration_status'] == 'unknown'
    assert 'otherLayer("group",()=>{' in chosen['text']
    assert 'const value=makeValue();' in chosen['text']
    assert 'verify(99)' not in chosen['text']


def test_factory_binds_custom_registration_name_before_admission():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'const register = title => it.futureMode(title, () => verify(1));\n'
           b'register("chosen");')
    programs = repository_test_programs({'s': {'path': '/app/factory.test.js', 'raw': raw}})['programs']
    factory, = [p for p in programs if 'factory_registration' in p]
    assert factory['kind'] == 'repository_test'
    assert factory['factory_registration']['cases'][0]['name'] == 'chosen'
    assert factory['factory_registration']['cases'][0]['registration_status'] == 'source_named_callback'


def test_unknown_uncalled_template_keeps_source_but_concrete_factory_keeps_helpers():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'import {helper} from "./support";\n'
           b'function register(title) {test.futureMode(title, () => helper());}\n'
           b'register("chosen");')
    sources = {'s': {'path': '/app/custom.test.js', 'raw': raw},
               'support': {'path': '/app/support.js', 'raw': b'export function helper() {return 42;}'}}
    programs = repository_test_programs(sources)['programs']
    template, = [p for p in programs if p['kind'] == 'registration_unknown']
    factory, = [p for p in programs if 'factory_registration' in p]
    assert template['registration_scope'] == 'function_template'
    assert 'test.futureMode(title' in template['text'] and 'import {helper}' in template['text']
    assert template['parts'] == []
    assert factory['kind'] == 'repository_test'
    assert factory['parts'][0]['source'] == 'support'
    assert factory['helper_dependencies'][0]['declaration']['source'] == 'support'


@pytest.mark.parametrize('source', [
    'const enabled=false; if(enabled) it("chosen",()=>verify(1));',
    'const enabled=false; enabled ? it("chosen",()=>verify(1)) : null;',
    'const enabled=false; enabled && it("chosen",()=>verify(1));',
    'const enabled=false; test.bundle("group",()=>{if(enabled){test("chosen",()=>verify(1));}});',
    'function register(){it("chosen",()=>verify(1));} const enabled=false; if(enabled) register();',
])
def test_leaf_and_concrete_factory_preserve_their_registration_guard(source):
    from eviweave.validation_programs import repository_test_programs
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    result = repository_test_programs({'s': {'path': '/app/guards.test.js', 'raw': source.encode()}})
    program, = [p for p in result['programs'] if p['name'] == 'chosen' or 'factory_registration' in p]
    harness = ('const seen=[]; const verify=x=>seen.push(x);'
               'const test=(name,body)=>body(); const it=test; test.bundle=(name,body)=>body();')
    def seen(code):
        executed = subprocess.run([node, '-e', harness + code + ';console.log(JSON.stringify(seen));'],
                                  capture_output=True, text=True, check=True)
        return json.loads(executed.stdout)
    assert seen(source) == seen(program['text']) == []
    assert result['unresolved'] == []


def test_nested_branch_setup_stays_with_its_leaf_and_keeps_the_control_source():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'const enabled=true; test.bundle("group",()=>{\n'
           b' if(enabled){test.settings({mode:"serial"});test("chosen",()=>verify(1));}\n'
           b' else {test.settings({mode:"wrong"});test("other",()=>verify(2));}\n});')
    program, = [p for p in repository_test_programs({'s': {'path': '/app/setup.test.js', 'raw': raw}})['programs']
                 if p['name'] == 'chosen']
    assert 'if(enabled)' in program['text'] and 'test.settings({mode:"serial"})' in program['text']
    assert 'wrong' not in program['text'] and 'verify(2)' not in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[]; let mode; const verify=x=>seen.push([mode,x]);'
               'const test=(name,body)=>body(); test.bundle=(name,body)=>body();'
               'test.settings=x=>mode=x.mode;')
    executed = subprocess.run([node, '-e', harness + program['text'] + ';console.log(JSON.stringify(seen));'],
                              capture_output=True, text=True, check=True)
    assert json.loads(executed.stdout) == [['serial', 1]]


def test_shorthand_destructuring_keeps_its_real_local_provider():
    from eviweave.validation_programs import repository_test_programs
    raw = b'const {inspect}=require("node:util"); it("chosen",()=>verify(inspect({x:1})));'
    program, = repository_test_programs({'s': {'path': '/app/destructure.test.js', 'raw': raw}})['programs']
    assert 'const {inspect}=require("node:util")' in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = 'const seen=[]; const verify=x=>seen.push(x);const it=(name,body)=>body();'
    executed = subprocess.run([node, '-e', harness + program['text'] + ';console.log(JSON.stringify(seen));'],
                              capture_output=True, text=True, check=True)
    assert json.loads(executed.stdout) == ['{ x: 1 }']


@pytest.mark.parametrize('source', [
    'describe("g",()=>{const value=1;beforeEach(()=>verify(value));{const value=2;it("chosen",()=>verify(value));}});',
    'test.bundle("g",()=>{const options={mode:"outer"};test.settings(options);{const options={mode:"inner"};test("chosen",()=>verify(options.mode));}});',
    'const enabled=true;test.bundle("g",()=>{if(enabled){test.settings({mode:"serial"});test("other",()=>verify(99));}test("chosen",()=>verify(1));});',
    'const enabled=false;test.bundle("g",()=>{if(enabled){test.settings({mode:"serial"});test("other",()=>verify(99));}test("chosen",()=>verify(1));});',
    'describe("g",()=>{{const value=1;beforeEach(()=>verify(value));}const value=2;it("chosen",()=>verify(value));});',
    'test.bundle("g",()=>{function unused(){test.settings({mode:"wrong"});}test("chosen",()=>verify(1));});',
    'const enabled=true;test.bundle("g",()=>{if(enabled){test.settings({mode:"serial"});test("chosen",()=>verify(1));}else{test.settings({mode:"wrong"});test("other",()=>verify(99));}});',
])
def test_sparse_scope_and_setup_projection_matches_real_javascript(source):
    from eviweave.validation_programs import repository_test_programs
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    result = repository_test_programs({'s': {'path': '/app/scopes.test.js', 'raw': source.encode()}})
    program, = [p for p in result['programs'] if p['name'].endswith('chosen')]
    harness = ('const seen=[];let current,mode=null;const verify=x=>seen.push([current,mode,x]);'
               'const test=(name,body)=>{const old=current;current=name;body();current=old;};const it=test;'
               'test.bundle=(name,body)=>body();const describe=test.bundle;'
               'test.settings=x=>mode=x.mode;const beforeEach=body=>body();')
    def selected(code):
        executed = subprocess.run([node, '-e', harness + code + ';console.log(JSON.stringify(seen));'],
                                  capture_output=True, text=True, check=True)
        return [row for row in json.loads(executed.stdout) if row[0] == 'chosen']
    assert selected(program['text']) == selected(source)
    assert 'verify(99)' not in program['text']
    assert 'wrong' not in program['text']
    assert result['unresolved'] == []


def test_unprojected_control_keeps_valid_scope_and_an_explicit_unknown_record():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'test.bundle("g",()=>{const value=1;test.settings({value});'
           b'switch(value){case 1:{const value=2;test("chosen",()=>verify(value));break;}}});')
    result = repository_test_programs({'s': {'path': '/app/unknown.test.js', 'raw': raw}})
    program, = [p for p in result['programs'] if p['name'] == 'chosen']
    assert program['source_context_status'] == 'unknown'
    assert any('source_control_context_not_projected:switch_statement' in issue['details']
               for issue in program['unresolved_contexts'])
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    checked = subprocess.run([node, '--check'], input=program['text'], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr


def test_logical_sequence_keeps_prior_setup_without_the_sibling_registration():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'const enabled=true;test.bundle("g",()=>{'
           b'enabled&&(test.settings({mode:"serial"}),test("other",()=>verify(99)));'
           b'test("chosen",()=>verify(1));});')
    result = repository_test_programs({'s': {'path': '/app/sequence.test.js', 'raw': raw}})
    program, = [p for p in result['programs'] if p['name'] == 'chosen']
    assert result['unresolved'] == []
    assert 'test.settings({mode:"serial"})' in program['text']
    assert 'verify(99)' not in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[];let mode=null;const verify=x=>seen.push([mode,x]);'
               'const test=(name,body)=>body();const it=test;test.bundle=(name,body)=>body();'
               'test.settings=x=>mode=x.mode;')
    executed = subprocess.run([node, '-e', harness + program['text'] + ';console.log(JSON.stringify(seen));'],
                              capture_output=True, text=True, check=True)
    assert json.loads(executed.stdout) == [['serial', 1]]


@pytest.mark.parametrize('operator,answer,executes', [
    ('&&', 'true', True), ('&&', 'false', False),
    ('||', 'false', True), ('||', 'true', False),
    ('??', 'null', True), ('??', '0', False),
])
def test_two_sequence_setups_share_one_effectful_guard(operator, answer, executes):
    from eviweave.validation_programs import repository_test_programs
    source = (f'let calls=0;function gate(){{calls++;return {answer};}}'
              'test.bundle("g",()=>{'
              f'gate(){operator}(test.settings({{mode:"first",add:1}}),'
              'it("other",()=>verify(-1)),test.settings({mode:"serial",add:2}));'
              'test("chosen",()=>verify(calls));});')
    result = repository_test_programs({'s': {'path': '/app/evaluation.test.js', 'raw': source.encode()}})
    program, = [p for p in result['programs'] if p['name'] == 'chosen']
    assert result['unresolved'] == []
    assert 'verify(-1)' not in program['text']
    node = shutil.which('node')
    if node is None:
        pytest.skip('Node is unavailable')
    harness = ('const seen=[];let current,mode=null,total=0;'
               'const verify=x=>seen.push([current,mode,total,x]);'
               'const test=(name,body)=>{const old=current;current=name;body();current=old;};const it=test;'
               'test.bundle=(name,body)=>body();test.settings=x=>{mode=x.mode;total+=x.add;};')
    def selected(code):
        executed = subprocess.run([node, '-e', harness + code + ';console.log(JSON.stringify(seen));'],
                                  capture_output=True, text=True, check=True)
        return [row for row in json.loads(executed.stdout) if row[0] == 'chosen']
    assert selected(program['text']) == selected(source) == [
        ['chosen', 'serial' if executes else None, 3 if executes else 0, 1]]


def test_value_dependent_registration_records_unknown_instead_of_unguarded_setup():
    from eviweave.validation_programs import repository_test_programs
    raw = (b'let calls=0;function gate(){calls++;return true;}'
           b'test.bundle("g",()=>{gate()&&((test.settings({mode:"first"}),'
           b'it("other",()=>verify(99)))&&test.settings({mode:"serial"}));'
           b'test("chosen",()=>verify(calls));});')
    result = repository_test_programs({'s': {'path': '/app/value.test.js', 'raw': raw}})
    program, = [p for p in result['programs'] if p['name'] == 'chosen']
    assert program['source_context_status'] == 'unknown'
    issues = [issue for issue in program['unresolved_contexts']
              if 'registration_operand_value_required' in issue['details']]
    assert issues
    assert all(b'test.settings' in raw[slice(*issue['subject']['range'])] for issue in issues)
    assert all(b'gate()&&' in raw[slice(*issue['context']['range'])] for issue in issues)
    assert 'test.settings' not in program['text'] and 'verify(99)' not in program['text']
    assert not _parser('.js').parse(program['text'].encode()).root_node.has_error


def carrier(raw, source, name, body, kind='formal_test'):
    start = raw.index(body)
    return {'id': name, 'source': source, 'name': name, 'start': start,
            'end': start + len(body), 'kind': kind, 'execution_actions': ['s1_c0']}


def test_original_rust_carrier_does_not_need_archived_slice_source():
    body = b'#[test]\nfn validation() { assert_eq!(convert(INPUT), "ok"); }'
    raw = b'const INPUT: &str = "value";\nfn convert(x: &str) -> &str { x }\n' + body + b'\n#[test]\nfn unrelated() { panic!("not a dependency"); }'
    result = recover_validation_programs([carrier(raw, 'new-version', 'validation', body)],
                                        {'new-version': {'path': '/app/job.rs', 'raw': raw}})
    p = result['programs'][0]
    assert p['source'] == 'new-version'
    assert 'const INPUT:' in p['text']
    assert 'fn convert(' in p['text']
    assert 'fn unrelated' not in p['text']
    assert p['execution_actions'] == ['s1_c0']
    assert result['unresolved'] == []


def test_helper_dependencies_and_versions_remain_separate():
    body = b'def test_value():\n    assert helper() == 3'
    raw = b'BASE = 2\ndef inner():\n    return BASE + 1\ndef helper():\n    return inner()\n' + body
    carriers = [carrier(raw, sid, 'test_value', body) for sid in ['v1', 'v2']]
    result = recover_validation_programs(carriers, {sid: {'path': '/app/test.py', 'raw': raw} for sid in ['v1', 'v2']})
    assert len(result['programs']) == 2
    assert len({p['id'] for p in result['programs']}) == 2
    assert all('BASE = 2' in p['text'] and 'def inner' in p['text'] for p in result['programs'])


def test_executed_program_preserves_whole_recorded_body():
    raw = b'from library import Client\nc = Client()\nprint(c.run())\n'
    c = carrier(raw, 'script', '<script>', raw, kind='executed_script')
    result = recover_validation_programs([c], {'script': {'path': '/tmp/probe.py', 'raw': raw}})
    assert result['programs'][0]['text'] == raw.decode()
    assert result['programs'][0]['ranges'] == [[0, len(raw)]]


def test_old_direct_carrier_is_requalified_from_its_source_role():
    raw = (b"path='module.py'\nwith open(path) as f:\n    src=f.read()\n"
           b"assert 'old' in src\nsrc=src.replace('old','new')\n"
           b"with open(path,'w') as f:\n    f.write(src)\n")
    c = carrier(raw, 'script', '<program>', raw, kind='direct_script')
    result = recover_validation_programs([c], {'script': {'path': '<inline>.py', 'raw': raw}})
    assert result['programs'] == []
    assert result['excluded'] == [{'carrier': '<program>', 'source': 'script',
                                   'reason': 'source_editor_not_validation'}]
    assert result['unresolved'] == []


def test_source_edit_followed_by_subject_validation_keeps_the_whole_program():
    raw = (b"path='module.py'\nsrc=open(path).read()\n"
           b"open(path,'w').write(src.replace('old','new'))\n"
           b"assert api.operation() == 1\n")
    c = carrier(raw, 'script', '<program>', raw, kind='direct_script')
    result = recover_validation_programs([c], {'script': {'path': '<inline>.py', 'raw': raw}})
    assert result['programs'][0]['text'] == raw.decode()
    assert result['excluded'] == []


def test_same_named_helper_inside_unrelated_function_is_not_visible():
    body = b'def test_value():\n    assert helper() == 3'
    raw = (b'BASE = 3\ndef unrelated():\n    def helper():\n        return "wrong context"\n'
           b'    return helper()\ndef helper():\n    return BASE\n' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'BASE = 3' in text and 'return BASE' in text
    assert 'wrong context' not in text
    assert 'def unrelated' not in text


def test_local_helper_shadows_global_helper():
    body = b'def test_value():\n    def helper():\n        return 3\n    assert helper() == 3'
    raw = b'def helper():\n    return "shadowed global"\n' + body
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    assert result['programs'][0]['text'] == body.decode()


def test_nested_js_suite_retains_fixture_without_parent_or_sibling_tests():
    body = b'it("target", () => { const r = new Reporter(output); assert(r.ready); })'
    raw = (b'const Stream = require("stream").PassThrough;\n'
           b'describe("outer", () => {\nlet output;\n'
           b'beforeEach(() => { output = new Stream(); });\n'
           b'describe("unrelated suite", () => {\n'
           b'let output = "wrong sibling state";\n'
           b'beforeEach(() => { throw new Error("wrong sibling fixture"); });\n'
           b'it("unrelated one", () => { console.log(output); });\n});\n'
           b'describe("inner", () => {\n' + body + b';\n'
           b'it("unrelated", () => { throw new Error("sibling must stay out"); });\n'
           b'});\n});\n')
    result = recover_validation_programs([carrier(raw, 'v', 'target', body)],
                                        {'v': {'path': '/app/tests.js', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'beforeEach' in text and 'new Stream()' in text
    assert 'let output;' in text and 'require("stream")' in text
    assert 'describe("outer"' in text and 'describe("inner"' in text
    assert 'unrelated' not in text and 'sibling must stay out' not in text
    assert 'wrong sibling state' not in text and 'wrong sibling fixture' not in text


def test_go_header_and_second_global_binding_are_recovered():
    body = b'func TestValue(t *testing.T) { require.Equal(t, 3, second) }'
    raw = (b'package sample\nimport ("testing"; "github.com/stretchr/testify/require")\n'
           b'var first, second = 2, 3\n' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'TestValue', body)],
                                        {'v': {'path': '/app/value_test.go', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'package sample' in text
    assert 'github.com/stretchr/testify/require' in text
    assert 'var first, second = 2, 3' in text


def test_go_type_provider_retains_original_declaration_envelope():
    declaration = b'type IARR []interface{}'
    body = b'func TestValue() { value := IARR{1}; _ = value }'
    raw = b'package sample\n' + declaration + b'\n' + body
    result = recover_validation_programs([carrier(raw, 'v', 'TestValue', body)],
                                        {'v': {'path': '/app/value_test.go', 'raw': raw}})
    program = result['programs'][0]
    assert program['text'] == 'package sample\n' + declaration.decode() + '\n' + body.decode()
    assert program['text'] == '\n'.join(raw[a:b].decode() for a, b in program['ranges'])
    assert not _parser('.go').parse(program['text'].encode()).root_node.has_error


def test_go_grouped_type_alias_retains_whole_original_group_and_dependencies():
    group = b'type (\n    // Keep the declaration comment and sibling syntax.\n    options struct { Values [width]int }\n    selected = options\n)'
    body = b'func TestValue() { value := selected{}; _ = value }'
    raw = b'package sample\nconst width = 2\n' + group + b'\ntype unrelated string\n' + body
    result = recover_validation_programs([carrier(raw, 'v', 'TestValue', body)],
                                        {'v': {'path': '/app/value_test.go', 'raw': raw}})
    program = result['programs'][0]
    assert group.decode() in program['text']
    assert 'const width = 2' in program['text']
    assert 'unrelated' not in program['text']
    assert program['text'].count(group.decode()) == 1
    assert program['text'] == '\n'.join(raw[a:b].decode() for a, b in program['ranges'])
    assert not _parser('.go').parse(program['text'].encode()).root_node.has_error


def test_go_local_type_shadow_does_not_pull_global_type_or_its_dependency():
    body = (b'func TestValue() {\n    type options struct { Value int }\n'
            b'    consume := func(value options) int { return value.Value }\n'
            b'    _ = consume(options{Value: 1})\n}')
    raw = (b'package sample\nconst hiddenWidth = 42\n'
           b'type options [hiddenWidth]int\n' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'TestValue', body)],
                                        {'v': {'path': '/app/value_test.go', 'raw': raw}})
    program = result['programs'][0]
    assert program['text'] == 'package sample\n' + body.decode()
    assert not _parser('.go').parse(program['text'].encode()).root_node.has_error


def test_python_parameter_shadows_global_provider_but_keeps_default_dependency():
    body = b'def test_value(helper: object = make_helper()):\n    assert helper() == 3'
    raw = (b'def helper():\n    return "unrelated global"\n'
           b'def make_helper():\n    return lambda: 3\n' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'def make_helper()' in text
    assert 'unrelated global' not in text


def test_python_explicit_fixture_parameters_keep_setup_and_fixture_dependencies():
    body = b'def test_value(resource, unused_setup):\n    assert resource == 3'
    raw = (b'from pytest import fixture as fx\nBASE = 3\n'
           b'@fx\ndef dependency():\n    return BASE\n'
           b'@fx(name="resource")\ndef provide(dependency):\n    return dependency\n'
           b'@fx\ndef unused_setup():\n    configure()\n'
           b'@fx\ndef unrelated():\n    wrong_fixture()\n' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'from pytest import fixture as fx' in text
    assert 'def provide(dependency)' in text and 'def dependency()' in text
    assert 'BASE = 3' in text and 'def unused_setup()' in text
    assert 'wrong_fixture' not in text


def test_string_interpolations_keep_helper_dependencies_in_python_and_javascript():
    for path, raw, body, definition in [
        ('x.py', b'def helper():\n    return "value"\ndef test_target():\n    assert f"{helper()}" == "value"',
         b'def test_target():\n    assert f"{helper()}" == "value"', 'def helper()'),
        ('x.js', b'function helper() { return "value"; }\nit("target", () => { check(`${helper()}`); });',
         b'it("target", () => { check(`${helper()}`); })', 'function helper()'),
    ]:
        result = recover_validation_programs([carrier(raw, 'v', 'target', body)],
                                            {'v': {'path': path, 'raw': raw}})
        assert definition in result['programs'][0]['text']


def test_python_method_bare_name_uses_global_and_self_member_uses_class():
    body = b'def test_value(self):\n        assert helper() == self.helper()'
    raw = (b'def helper():\n    return "global helper"\n'
           b'class TestValue:\n    def helper(self):\n        return "class helper"\n' +
           b'    ' + body + b'\n    def test_unrelated(self):\n        assert False\n')
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'global helper' in text and 'class helper' in text
    assert 'test_unrelated' not in text


def test_python_method_bare_name_does_not_resolve_same_class_method():
    body = b'def test_value(self):\n        assert helper() == 3'
    raw = (b'def helper():\n    return 3\n'
           b'class TestValue:\n    def helper(self):\n        return "wrong class provider"\n    ' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'def helper():\n    return 3' in text
    assert 'wrong class provider' not in text


def test_python_member_name_is_not_shadowed_by_a_local_parameter():
    body = b'def test_value(self, helper):\n        assert helper() == self.helper()'
    raw = (b'def helper():\n    return "unrelated global"\n'
           b'class TestValue:\n    def helper(self):\n        return 3\n    ' + body)
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'def helper(self)' in text
    assert 'unrelated global' not in text


def test_javascript_var_inside_control_block_remains_function_scoped():
    body = b'it("target", () => { check(output); })'
    raw = (b'let output = "wrong global";\ndescribe("suite", () => {\n'
           b'if (true) { var output = "suite fixture"; }\n' + body + b';\n});')
    result = recover_validation_programs([carrier(raw, 'v', 'target', body)],
                                        {'v': {'path': '/app/tests.js', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'var output = "suite fixture"' in text
    assert 'wrong global' not in text
    assert 'describe("suite"' in text


def test_python_class_hooks_keep_dependencies_without_sibling_tests_or_hooks():
    body = b'def test_value(self):\n        assert self.value == 3'
    raw = (b'BASE = 3\ndef helper():\n    return BASE\n'
           b'class TestOther:\n    def setUp(self):\n        unrelated_setup()\n'
           b'class TestValue:\n    @classmethod\n    def setUpClass(cls):\n        cls.shared = helper()\n'
           b'    def setup_method(self):\n        self.value = helper()\n'
           b'    def teardown_method(self):\n        cleanup(self.value)\n    ' + body +
           b'\n    def test_other(self):\n        unrelated_test()\n')
    result = recover_validation_programs([carrier(raw, 'v', 'test_value', body)],
                                        {'v': {'path': '/app/test.py', 'raw': raw}})
    text = result['programs'][0]['text']
    assert 'setUpClass' in text and '@classmethod' in text
    assert 'setup_method' in text and 'teardown_method' in text
    assert 'BASE = 3' in text and 'def helper()' in text
    assert 'unrelated_setup' not in text and 'unrelated_test' not in text
    assert 'class TestValue:' not in text


def test_repository_module_editor_is_excluded_using_discovered_unit_kind():
    from eviweave.validation_programs import repository_test_programs

    raw = (b"path='module.py'\nsrc=open(path).read()\nassert 'old' in src\n"
           b"open(path,'w').write(src.replace('old','new'))\n")
    sources = {'v': {'path': '/app/source_update.py', 'raw': raw}}
    result = repository_test_programs(sources)
    assert result['programs'] == []
    assert [row['reason'] for row in result['excluded']] == ['source_editor_not_validation']
    assert sources['v']['raw'] == raw
    # Old inventories need not carry discovery metadata. A stale display name
    # must not bypass the structural module/script classification.
    old = carrier(raw, 'v', 'test_legacy_display_name', raw, kind='repository_test')
    assert recover_validation_programs([old], sources)['programs'] == []


def test_repository_declared_test_survives_editor_statements_in_same_source():
    from eviweave.validation_programs import repository_test_programs

    raw = (b"path='module.py'\nsrc=open(path).read()\nassert 'old' in src\n"
           b"open(path,'w').write(src.replace('old','new'))\n"
           b"def test_behavior():\n    assert api.operation() == 1\n")
    result = repository_test_programs({'v': {'path': '/app/test_behavior.py', 'raw': raw}})
    program, = result['programs']
    assert program['name'] == 'test_behavior'
    assert 'api.operation()' in program['text'] and "open(path,'w')" not in program['text']
    assert result['excluded'] == []


def test_repository_module_editor_with_validation_call_stays_eligible():
    from eviweave.validation_programs import repository_test_programs

    raw = (b"path='module.py'\nsrc=open(path).read()\n"
           b"open(path,'w').write(src.replace('old','new'))\n"
           b"assert api.operation() == 1\n")
    result = repository_test_programs({'v': {'path': '/app/check_behavior.py', 'raw': raw}})
    program, = result['programs']
    assert program['text'] == raw.decode()
    assert result['excluded'] == []


def test_imported_factory_binds_renamed_properties_and_retains_the_consumer():
    from eviweave.validation_programs import repository_test_programs

    common = (b'export function registerMatrix(config: any) {\n'
              b' const runner = config.Builder.create();\n'
              b' describe("matrix", () => { for (const record of config.examples) {\n'
              b'  it(record.label, () => {\n'
              b'   const flags = record.flags;\n'
              b'   expect(runner.execute(record.input, flags)).toBe(record.output);\n'
              b'   record.after?.();\n'
              b'  });\n } });\n}\n'
              b'export function unrelated() { throw "unrelated helper"; }')
    invocation = (b'buildCases({Builder: Subject, examples: [\n'
                  b' {label:"first", input:"one", output:"ONE", flags:{mode:true}},\n'
                  b' {label:"second", input:"two", output:"TWO", after:()=>cleanup()}\n]})')
    raw = (b'import {registerMatrix as buildCases} from "./support";\n'
           b'import Subject from "../subject";\n'
           b'describe("outer", () => {\n' + invocation +
           b'; it("unrelated",()=>{throw "sibling"}); });')
    sources = {'test': {'path': '/app/test/cases.test.ts', 'raw': raw},
               'support': {'path': '/app/test/support.ts', 'raw': common}}
    result = repository_test_programs(sources)
    program, = [p for p in result['programs'] if 'factory_registration' in p]
    registration = program['factory_registration']
    assert [case['name'] for case in registration['cases']] == ['first', 'second']
    assert program['body_range'] == [raw.index(invocation), raw.index(invocation) + len(invocation)]
    assert 'sibling' not in program['text'] and 'describe("outer"' in program['text']
    reads = [row['actual']['text'] for case in registration['cases'] for row in case['bindings']]
    assert '"one"' in reads and '"ONE"' in reads and '{mode:true}' in reads
    assert '()=>cleanup()' in reads
    assert all(row['actual']['source'] == 'test' for case in registration['cases'] for row in case['bindings'])
    part, = program['parts']
    attached = '\n'.join(common[a:b].decode() for a, b in part['ranges'])
    assert 'runner.execute(record.input, flags)' in attached
    assert 'record.after?.()' in attached and 'unrelated helper' not in attached
    assert not any(p['source'] == 'support' for p in result['programs'])


def test_local_factory_and_destructured_formals_preserve_actual_case_bindings():
    from eviweave.validation_programs import repository_test_programs

    raw = (b'function rows({fixtures: entries}: any) {\n'
           b' for (const entry of entries) { test(entry.title,()=>check(entry.payload)); }\n'
           b'}\nrows({fixtures:[{title:"bound",payload:7}]});')
    result = repository_test_programs({'v': {'path': '/app/test.ts', 'raw': raw}})
    program, = result['programs']
    case, = program['factory_registration']['cases']
    assert case['name'] == 'bound'
    assert any(row['actual']['text'] == '7' for row in case['bindings'])
    assert program['parts'] == []
    assert 'function rows' in program['text']


def test_factory_iteration_without_static_actual_retains_its_unresolved_reason():
    from eviweave.validation_programs import repository_test_programs

    raw = (b'function matrix(items: any) {for(const item of items){it(item.name,()=>check(item));}}\n'
           b'matrix(loadCases());')
    program, = repository_test_programs({'v': {'path': '/app/test.ts', 'raw': raw}})['programs']
    registration = program['factory_registration']
    assert registration['cases'] == []
    assert [row['reason'] for row in registration['unresolved']] == ['factory_iteration_not_literal_array']
    assert registration['arguments'][0]['actual']['text'] == 'loadCases()'


def test_cross_test_go_helper_closure_retains_harness_without_sibling_tests():
    body = b'func TestValue(t *testing.T) { expectRun(t, "value", nil, 3) }'
    raw = b'package p_test\nimport "testing"\n' + body
    helper = (b'package p_test\nimport "testing"\nconst output = "out"\n'
              b'func expectRun(t *testing.T, input string, opts any, expected int) {\n'
              b' result := compileRun(input); if result[output] != expected {t.Fatal(result)}\n}\n'
              b'func compileRun(input string) map[string]int { return VM(Compile(Parse(input))).Run() }\n'
              b'func TestUnrelated(t *testing.T) { panic("sibling") }')
    sources = {'entry': {'path': '/app/case_test.go', 'raw': raw},
               'helper': {'path': '/app/vm_test.go', 'raw': helper},
               'wrong-package': {'path': '/app/other_test.go', 'raw': b'package other\nfunc expectRun(){}'},
               'wrong-dir': {'path': '/elsewhere/vm_test.go', 'raw': b'package p_test\nfunc expectRun(){}'}}
    result = recover_validation_programs([carrier(raw, 'entry', 'TestValue', body)], sources)
    program, = result['programs']
    part, = program['parts']
    assert part['source'] == 'helper'
    text = '\n'.join(helper[a:b].decode() for a, b in part['ranges'])
    assert 'func expectRun' in text and 'func compileRun' in text and 'const output' in text
    assert 'VM(Compile(Parse(input))).Run()' in text
    assert 'TestUnrelated' not in text and 'sibling' not in text
    assert program['text'].endswith(body.decode())
    assert any(edge['reference']['text'] == 'expectRun' and edge['basis'] == 'same_directory_go_package'
               for edge in program['helper_dependencies'])
    edge = next(edge for edge in program['helper_dependencies'] if edge['reference']['text'] == 'expectRun')
    bound = next(argument for argument in edge['arguments'] if argument['formal']['text'] == 'input')
    assert bound['actuals'][0]['text'] == '"value"'
    assert bound['formal']['source'] == 'helper' and bound['actuals'][0]['source'] == 'entry'
    assert edge['invocation']['text'] == 'expectRun(t, "value", nil, 3)'
    assert result['unresolved'] == []


def test_cross_file_helper_versions_bind_only_to_the_entry_with_a_compiler_read():
    body = b'func TestValue() { check("input") }'
    raw = b'package p\n' + body
    sources = {'entry': {'path': '/app/case_test.go', 'raw': raw},
               'old': {'path': '/app/helper_test.go', 'raw': b'package p\nfunc check(input string) { old(input) }'},
               'new': {'path': '/app/helper_test.go', 'raw': b'package p\nfunc check(input string) { current(input) }'}}
    result = recover_validation_programs([carrier(raw, 'entry', 'TestValue', body)], sources)
    assert result['programs'][0]['parts'] == []
    issue, = result['unresolved']
    assert issue['reason'] == 'helper_source_version_not_bound'
    assert {row['source'] for row in issue['alternatives']} == {'old', 'new'}

    result = recover_validation_programs(
        [carrier(raw, 'entry', 'TestValue', body)], sources,
        compiler_views={'entry': {'/app/helper_test.go': 'old'}},
    )
    assert result['unresolved'] == []
    assert [part['source'] for part in result['programs'][0]['parts']] == ['old']


def test_go_parameter_and_javascript_local_shadow_do_not_import_unrelated_helper():
    go_body = b'func TestValue(check func(string)) { check("input") }'
    go_raw = b'package p\n' + go_body
    js_body = b'it("target",()=>{ const check=(input)=>input; check("input"); })'
    js_raw = b'import {check} from "./helper";\n' + js_body
    for path, raw, body, helper_path, helper_raw in [
        ('/app/x_test.go', go_raw, go_body, '/app/helper_test.go', b'package p\nfunc check(input string){wrong()}'),
        ('/app/x.test.ts', js_raw, js_body, '/app/helper.ts', b'export function check(input: string){wrong()}'),
    ]:
        result = recover_validation_programs([carrier(raw, 'entry', 'target', body)],
            {'entry': {'path': path, 'raw': raw}, 'helper': {'path': helper_path, 'raw': helper_raw}})
        assert result['programs'][0]['parts'] == []


def test_javascript_helper_closure_stops_at_imported_application_class():
    body = b'it("target",()=>{verify(new Subject(), "value");})'
    raw = b'import {verify} from "./support"; import Subject from "./subject";\n' + body
    support = (b'import Subject from "./subject";\n'
               b'export function verify(subject: Subject, input: string) { expect(subject.run(input)).toBe(3); }')
    subject = b'export default class Subject { run(input: string) { unrelatedApplication(); return 3; } }'
    result = recover_validation_programs([carrier(raw, 'entry', 'target', body)],
        {'entry': {'path': '/app/test.ts', 'raw': raw},
         'support': {'path': '/app/support.ts', 'raw': support},
         'subject': {'path': '/app/subject.ts', 'raw': subject}})
    program, = result['programs']
    assert program['support_sources'] == ['entry', 'support']


def test_imported_namespace_arrow_factory_uses_its_actual_callsite():
    from eviweave.validation_programs import repository_test_programs

    helper = b'export const matrix = items => {for(const item of items){it(item.title,()=>check(item.input));}};'
    raw = b'import * as support from "./support";\nsupport.matrix([{title:"one",input:1}]);'
    result = repository_test_programs({'entry': {'path': '/app/test.ts', 'raw': raw},
                                       'helper': {'path': '/app/support.ts', 'raw': helper}})
    program, = result['programs']
    case, = program['factory_registration']['cases']
    assert case['name'] == 'one'
    assert program['parts'][0]['source'] == 'helper'


def test_cross_file_helper_can_bind_back_to_the_entry_source_version():
    body = b'func TestValue() { check("input") }'
    old = b'package p\nfunc leaf(input string) { oldOperation(input) }\n' + body
    new = b'package p\nfunc leaf(input string) { newOperation(input) }\n' + body
    helper = b'package p\nfunc check(input string) { leaf(input) }'
    result = recover_validation_programs([carrier(old, 'old', 'TestValue', body)],
        {'old': {'path': '/app/case_test.go', 'raw': old},
         'new': {'path': '/app/case_test.go', 'raw': new},
         'helper': {'path': '/app/helper_test.go', 'raw': helper}})
    program, = result['programs']
    assert 'oldOperation' in program['text'] and 'newOperation' not in program['text']
    assert program['support_sources'] == ['old', 'helper']
    assert result['unresolved'] == []


def test_unparsed_imported_helper_remains_a_source_failure_with_its_version():
    body = b'it("target",()=>check("input"))'
    raw = b'import {check} from "./helper";\n' + body
    sources = {'entry': {'path': '/app/test.ts', 'raw': raw},
               'bad': {'path': '/app/helper.ts', 'raw': b'export function check(input: string) {'}}
    result = recover_validation_programs([carrier(raw, 'entry', 'target', body)], sources)
    assert result['programs'][0]['parts'] == []
    assert any(row['source'] == 'bad' and row['reason'] == 'helper_source_parse_error'
               and row['errors'] for row in result['unresolved'])


def test_factory_locals_and_uncalled_nested_templates_keep_their_lexical_owner():
    from eviweave.validation_programs import repository_test_programs

    raw = (b'function matrix(config: any) {\n'
           b' const entries = config.actual;\n'
           b' function unused() { const entries = config.other; it("unused",()=>wrong()); }\n'
           b' for(const item of entries) {it(item.name,()=>check(item.input));}\n'
           b'}\nmatrix({actual:[{name:"bound",input:3}],other:[{name:"wrong",input:4}]});')
    program, = repository_test_programs({'v': {'path': '/app/test.ts', 'raw': raw}})['programs']
    case, = program['factory_registration']['cases']
    assert case['name'] == 'bound'
    assert any(row['actual']['text'] == '3' for row in case['bindings'])
    assert not any(row['actual']['text'] == '4' for row in case['bindings'])


def test_go_cross_file_variadic_helper_keeps_each_actual_input():
    body = b'func TestValue() { check("first", "second") }'
    raw = b'package p\n' + body
    helper = b'package p\nfunc check(inputs ...string) { observe(inputs) }'
    result = recover_validation_programs([carrier(raw, 'entry', 'TestValue', body)],
        {'entry': {'path': '/app/case_test.go', 'raw': raw},
         'helper': {'path': '/app/helper_test.go', 'raw': helper}})
    edge, = result['programs'][0]['helper_dependencies']
    argument, = edge['arguments']
    assert argument['kind'] == 'variadic' and argument['formal']['text'] == 'inputs'
    assert [actual['text'] for actual in argument['actuals']] == ['"first"', '"second"']


def test_javascript_expression_body_and_loop_bindings_shadow_imported_helpers():
    body = b'it("target",()=>{ const use = check => check("local"); for(const check of localChecks){check("row");} })'
    raw = b'import {check} from "./helper";\n' + body
    helper = b'export function check(input: string){ wrongSource(input); }'
    result = recover_validation_programs([carrier(raw, 'entry', 'target', body)],
        {'entry': {'path': '/app/test.ts', 'raw': raw},
         'helper': {'path': '/app/helper.ts', 'raw': helper}})
    assert result['programs'][0]['parts'] == []


def test_factory_selects_the_bound_arrow_from_a_grouped_variable_declaration():
    from eviweave.validation_programs import repository_test_programs

    declarations = (b'export const first = items => {for(const row of items){it(row.name,()=>check(row));}},\n'
                    b' second = items => {for(const row of items){it(row.label,()=>check(row));}};')
    actual = b'second([{name:"wrong",label:"bound"}]);'
    for sources in [
        {'entry': {'path': '/app/test.ts', 'raw': b'import {second} from "./support";\n' + actual},
         'support': {'path': '/app/support.ts', 'raw': declarations}},
        {'entry': {'path': '/app/test.ts', 'raw': declarations + b'\n' + actual}},
    ]:
        program, = repository_test_programs(sources)['programs']
        case, = program['factory_registration']['cases']
        assert case['name'] == 'bound'
        assert 'row.label' in program['factory_registration']['factory']['text']


def test_factory_comment_nodes_do_not_occupy_argument_or_parameter_slots():
    from eviweave.validation_programs import repository_test_programs

    raw = (b'function matrix(/*parameter*/items: any) {for(const row of items){it(/*label*/row.name,()=>check(row));}}\n'
           b'matrix(/*argument*/[{name:"bound"}]);')
    program, = repository_test_programs({'v': {'path': '/app/test.ts', 'raw': raw}})['programs']
    case, = program['factory_registration']['cases']
    assert case['name'] == 'bound'
    assert program['factory_registration']['arguments'][0]['actual']['text'] == '[{name:"bound"}]'


def test_go_range_binding_does_not_attach_same_named_package_helper():
    body = b'func TestValue() { for _, check := range checks { check("input") } }'
    raw = b'package p\n' + body
    helper = b'package p\nfunc check(input string){wrongSource(input)}'
    result = recover_validation_programs([carrier(raw, 'entry', 'TestValue', body)],
        {'entry': {'path': '/app/case_test.go', 'raw': raw},
         'helper': {'path': '/app/helper_test.go', 'raw': helper}})
    assert result['programs'][0]['parts'] == []


def test_go_package_binding_compares_names_with_legal_whitespace():
    body = b'func TestValue() { check("input") }'
    raw = b'package p\n' + body
    helper = b'package  p\nfunc check(input string){observe(input)}'
    result = recover_validation_programs([carrier(raw, 'entry', 'TestValue', body)],
        {'entry': {'path': '/app/case_test.go', 'raw': raw},
         'helper': {'path': '/app/helper_test.go', 'raw': helper}})
    assert result['programs'][0]['parts'][0]['source'] == 'helper'


def test_only_used_name_from_a_grouped_import_adds_its_helper():
    body = b'it("target",()=>used("input"))'
    raw = b'import {used, unrelated} from "./support";\n' + body
    helper = (b'export function used(input: string){observe(input)}\n'
              b'export function unrelated(input: string){wrongSource(input)}')
    result = recover_validation_programs([carrier(raw, 'entry', 'target', body)],
        {'entry': {'path': '/app/test.ts', 'raw': raw},
         'helper': {'path': '/app/support.ts', 'raw': helper}})
    part, = result['programs'][0]['parts']
    text = '\n'.join(helper[a:b].decode() for a, b in part['ranges'])
    assert 'function used' in text and 'wrongSource' not in text


def test_default_import_back_to_the_entry_uses_its_bound_historical_name():
    body = b'it("target",()=>wrapper())'
    old = b'import {wrapper} from "./support";\nexport default function oldHelper(){observe("old")}\n' + body
    new = b'import {wrapper} from "./support";\nexport default function newHelper(){observe("new")}\n' + body
    helper = b'import invoke from "./test";\nexport function wrapper(){invoke()}'
    result = recover_validation_programs([carrier(old, 'old', 'target', body)],
        {'old': {'path': '/app/test.ts', 'raw': old},
         'new': {'path': '/app/test.ts', 'raw': new},
         'helper': {'path': '/app/support.ts', 'raw': helper}})
    program, = result['programs']
    assert 'function oldHelper' in program['text'] and 'newHelper' not in program['text']
    assert program['support_sources'] == ['old', 'helper']
    assert result['unresolved'] == []
