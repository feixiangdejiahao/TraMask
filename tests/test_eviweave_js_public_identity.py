import hashlib
import json
import pytest

from eviweave.js_public_identity import bind_js_public_identities, imported_value_calls
from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports


def source(path, text):
    return {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def setup(code):
    module = 'export const convert = (x: unknown) => x;\n'
    sources = {path: source(path, text) for path, text in {
        '/app/src/target.ts': module,
        '/app/src/other.ts': module,
        '/app/src/index.ts': 'export * as Target from "./target.js";\nexport * as Other from "./other.js";\n',
    }.items()}
    program = {'id': 'probe', 'name': 'probe', 'path': '/app/tests/probe.ts', 'text': code}
    issue = 'Support convert(value).'
    patch = ('diff --git a/src/target.ts b/src/target.ts\n--- /dev/null\n+++ b/src/target.ts\n'
             '@@ -0,0 +1,1 @@\n+' + module)
    projection = project_material_ports([program], [program_profile(program)], public_guidance(issue, patch))
    metadata = [source('/app/package.json', json.dumps({'name': 'example', 'exports': {
        '.': './src/index.ts', './*': './src/*.ts', './internal/*': None}}))]
    submitted = {path: s['sha256'] for path, s in sources.items()}
    return [program], projection, issue, patch, sources, submitted, metadata


def test_barrel_namespaces_retain_target_and_remove_proven_foreign_credit():
    data = setup('import {Target as T, Other as O} from "example"; T.convert(1); O.convert(1);')
    original = repr(data)
    result = bind_js_public_identities(*data)
    assert [x['status'] for x in result['receipts']['occurrences']] == ['match', 'foreign']
    assert result['receipts']['removed_roots'][0]['api'] == 'example.Other.convert'
    assert not result['projection']['programs'][0]['example.Other.convert'][0]['targets']
    assert result['projection']['programs'][0]['example.Target.convert'][0]['targets']
    assert repr(data) == original


def test_direct_named_import_and_namespace_subpath_have_one_declaration():
    result = bind_js_public_identities(*setup(
        'import {convert as run} from "example/target"; '
        'import * as T from "example/target"; run(1); T.convert(2);'))
    records = result['receipts']['occurrences']
    assert {r['status'] for r in records} == {'match'}
    assert len({r['declaration'] for r in records}) == 1


def test_value_call_binds_import_export_and_respects_local_shadowing_and_type_only_imports():
    raw = b'''import { run as renamed, type Alias } /* keep */ from "./a";
import type * as T from "./a";
import * as /* namespace */ ns\tfrom "./b";
renamed(1); ns.run(2); Alias(3); T.run(4);
function f(renamed) { renamed(5); }'''
    assert list(imported_value_calls(raw, '.ts')) == [('./a', ('run',)), ('./b', ('run',))]


@pytest.mark.parametrize('scope', [b'function run(f) {', b'(() => { const f = noop;'])
def test_clipped_calls_with_another_possible_binding_do_not_credit_the_import(scope):
    raw = b'import {run as f} from "./a";\n' + scope + b' await f({\n... [middle omitted] ...\n}'
    assert list(imported_value_calls(raw, '.ts')) == []


def test_shadowed_import_and_missing_conditional_module_remain_unknown():
    data = setup('import {Other as O} from "example"; function check(O: any) { O.convert(1) }')
    result = bind_js_public_identities(*data)
    assert {r['status'] for r in result['receipts']['occurrences']} == {'unknown'}
    assert not result['receipts']['removed_roots']
    data = setup('import * as O from "example/other"; O.convert(1);')
    data[-1][0]['text'] = json.dumps({'name': 'example', 'exports': {'./other': {'import': './src/other.ts'}}})
    assert bind_js_public_identities(*data)['receipts']['occurrences'][0]['status'] == 'unknown'


def test_unmatched_submitted_postimage_never_constrains_public_name():
    data = setup('import * as O from "example/other"; O.convert(1);')
    data[5]['/app/src/target.ts'] = 'different-submitted-version'
    result = bind_js_public_identities(*data)
    assert result['projection']['programs'][0] is data[1]['programs'][0]
    assert not result['receipts']['expected_declarations']
    assert result['receipts']['issues'][0]['reason'] == 'submitted_patch_module_unresolved'


def test_named_reexport_resolves_to_original_declared_operation():
    data = setup('import {convert as run} from "example/bridge"; run(1);')
    entry = source('/app/src/bridge.ts', 'export {convert} from "./target.js";')
    data[4][entry['path']], data[5][entry['path']] = entry, entry['sha256']
    result = bind_js_public_identities(*data)
    assert result['receipts']['occurrences'][0]['status'] == 'match'
    assert result['receipts']['occurrences'][0]['declaration'][0] == '/app/src/target.ts'


def test_blocked_longer_export_pattern_does_not_fall_back_to_shorter_pattern():
    data = setup('import * as O from "example/internal/other"; O.convert(1);')
    entry = source('/app/src/internal/other.ts', 'export const convert = (x: unknown) => x;')
    data[4][entry['path']], data[5][entry['path']] = entry, entry['sha256']
    assert bind_js_public_identities(*data)['receipts']['occurrences'][0]['status'] == 'unknown'


def test_unparsed_other_declaration_does_not_erase_a_complete_export():
    data = setup('import * as O from "example/other"; O.convert(1);')
    entry = source('/app/src/other.ts', 'export interface Unsupported<out A> {}\n'
                   'export const convert = (x: unknown) => x;\n')
    data[4][entry['path']], data[5][entry['path']] = entry, entry['sha256']
    result = bind_js_public_identities(*data)
    assert result['receipts']['occurrences'][0]['status'] == 'foreign'
    assert result['receipts']['issues'][0]['reason'] == 'module_source_parse_error'


@pytest.mark.parametrize('bridge', [
    'import {convert as original} from "./target.js"; export const convert = original;',
    'import * as Target from "./target.js"; export const convert = Target.convert;',
])
def test_exported_const_alias_preserves_actual_function_identity(bridge):
    data = setup('import {convert} from "example/bridge"; convert(1);')
    entry = source('/app/src/bridge.ts', bridge)
    data[4][entry['path']], data[5][entry['path']] = entry, entry['sha256']
    result = bind_js_public_identities(*data)
    assert result['receipts']['occurrences'][0]['status'] == 'match'


@pytest.mark.parametrize('declaration', [
    'export const convert = factory();',
    'export let convert = (x: unknown) => x;',
    'export function convert(x: unknown) {return x}; convert = other;',
    'export function convert(x: unknown) {return x}; [convert] = [other];',
    'export function convert(x: unknown) {return x}; ({x: convert} = {x: other});',
    'export function convert(x: unknown) {return x}; for (convert of functions) {}',
])
def test_unproved_or_mutable_function_value_is_not_a_different_function(declaration):
    data = setup('import * as O from "example/other"; O.convert(1);')
    entry = source('/app/src/other.ts', declaration)
    data[4][entry['path']], data[5][entry['path']] = entry, entry['sha256']
    assert bind_js_public_identities(*data)['receipts']['occurrences'][0]['status'] == 'unknown'


def test_host_foreign_credit_does_not_trim_embedded_program_operation():
    data = setup('import {Other as O} from "example"; O.convert(1); execute("convert(1)");')
    result = bind_js_public_identities(*data)
    assert result['receipts']['removed_roots']
    before = [link for rows in data[1]['programs'][0].values() for row in rows
              for links in row['target_bindings'].values() for link in links
              if link['basis'] == 'embedded_public_operation']
    after = [link for rows in result['projection']['programs'][0].values() for row in rows
             for links in row['target_bindings'].values() for link in links
             if link['basis'] == 'embedded_public_operation']
    assert before and before == after
