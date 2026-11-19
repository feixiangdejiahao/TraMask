import hashlib
import json
import subprocess
import pytest

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.source_task_entries import source_task_entries
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources


def experiment(tmp_path, before, after, code, *, auxiliary=(), package=None, kind='formal_test'):
    target = tmp_path / 'src/impl.ts'
    target.parent.mkdir()
    target.write_text(before)
    for relative, text in auxiliary:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if package is not None:
        (tmp_path / 'package.json').write_text(json.dumps(package))
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    target.write_text(after)
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {}
    for file in tmp_path.rglob('*'):
        if file.is_file() and '.git' not in file.parts:
            text = file.read_text()
            sources[str(file)] = {'path': str(file), 'text': text,
                                 'sha256': hashlib.sha256(text.encode()).hexdigest()}
    submitted = {p: row['sha256'] for p, row in sources.items()}
    program = {'id': 'probe', 'path': str(tmp_path / 'test/probe.test.ts'),
               'name': 'probe', 'kind': kind, 'text': code}
    analysis = program_profile(program)
    result = source_task_entries([program], [analysis], patch, sources, submitted)
    guidance = public_guidance('Preserve the input relationships.', patch)
    control = project_material_ports([program], [analysis], guidance,
        prepared=prepare_port_sources([program], [analysis], guidance))
    prepared = prepare_port_sources([program], [analysis], guidance, task_entries=result['entries'])
    projected = project_material_ports([program], [analysis], guidance, prepared=prepared)
    return result, control, projected


def targets(projection):
    return {target for operations in projection['programs'] for rows in operations.values()
            for row in rows for target in row['targets']}


def test_changed_exported_arrow_is_bound_without_public_name_words(tmp_path):
    result, control, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt as run} from "../src/impl.ts"; run({nested: 1});')
    assert not targets(control)
    assert targets(projected) == {'../src/impl.ts.adapt'}
    entry = result['entries']['probe'][0]
    assert entry['receipts'][0]['source_path'][0]['basis'] == 'changed_callable_body'


def test_checker_input_keeps_its_source_without_native_task_entries(tmp_path):
    result, control, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt as run} from "../src/impl.ts"; run({nested: 1});',
        kind='validation_input')
    assert result['changed_callables']
    assert not result['entries']
    assert any(row['program'] == 'probe' and row['reason'] == 'input_source_requires_its_consumer_task_entry'
               for row in result['unresolved'])
    assert control == projected
    assert projected['programs'][0]['../src/impl.ts.adapt'][0]['ports']


@pytest.mark.parametrize('extension', ['.ts', '.js'])
def test_absolute_module_import_reaches_exact_changed_export(tmp_path, extension):
    entrypoint = tmp_path / 'src/index.ts'
    code = f'import {{adapt as run}} from "{entrypoint}"; run({{nested: 1}});'
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n', code,
        auxiliary=[('src/index.ts', f'export {{adapt}} from "./impl{extension}";\n')])
    assert targets(projected) == {str(entrypoint) + '.adapt'}
    route = result['entries']['probe'][0]['receipts'][0]['source_path']
    assert route[-1]['path'] == str(tmp_path / 'src/impl.ts')
    assert not [row for row in result['unresolved'] if row['reason'] == 'validation_import_module_unresolved']


def test_uncaptured_absolute_module_is_not_guessed_from_leaf_name(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt} from "/uncaptured/impl.ts"; adapt(1);')
    assert not targets(projected)
    assert result['unresolved'][0]['reason'] == 'validation_import_module_unresolved'


def test_unchanged_wrapper_reaches_changed_bound_implementation(tmp_path):
    result, _, projected = experiment(tmp_path,
        'const inner = (x: unknown) => x;\nexport const outer = (x: unknown) => inner(x);\n',
        'const inner = (x: unknown) => [x];\nexport const outer = (x: unknown) => inner(x);\n',
        'import {outer} from "../src/impl.ts"; outer(1);')
    assert targets(projected) == {'../src/impl.ts.outer'}
    route = result['entries']['probe'][0]['receipts'][0]['source_path']
    assert [row['name'] for row in route] == ['outer', 'inner']
    assert route[0]['call_range']


def test_equal_leaf_in_foreign_module_and_shadowed_parameter_supply_no_entry(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt} from "../src/other.ts"; adapt(1);\n'
        'function check(adapt: (x: number) => unknown) {adapt(1)}',
        auxiliary=[('src/other.ts', 'export const adapt = (x: unknown) => x;\n')])
    assert not result['entries']
    assert not targets(projected)


def test_uncalled_nested_body_does_not_connect_wrapper_to_changed_import(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {outer} from "../src/wrapper.ts"; outer(1);',
        auxiliary=[('src/wrapper.ts', ('import {adapt} from "./impl.ts";\n'
                    'export function outer(x: unknown) {const dormant = () => adapt(x); return x}\n'))])
    assert not result['entries']
    assert not targets(projected)


@pytest.mark.parametrize('option', ['conditions=source', ['conditions=source']])
@pytest.mark.parametrize('kind', ['formal_test', 'repository_test'])
def test_real_conditional_package_export_uses_recorded_mocha_condition(tmp_path, option, kind):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt} from "example"; it("nested", () => adapt(1));',
        package={'name': 'example', 'exports': {'.': {'source': './src/impl.ts',
                                                    'default': './out/impl.js'}},
                 'mocha': {'node-option': option}}, kind=kind)
    assert targets(projected) == {'example.adapt'}
    receipt = result['entries']['probe'][0]['receipts'][0]['module_conditions']
    assert receipt['field'] == 'mocha.node-option' and receipt['conditions'] == ('source',)


def test_nested_unmatched_export_continues_outer_default(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (x: unknown) => x;\n',
        'export const adapt = (x: unknown) => [x];\n',
        'import {adapt} from "example"; adapt(1);',
        package={'name': 'example', 'exports': {'.': {
            'source': {'browser': './browser.ts'}, 'default': './src/impl.ts'}},
            'mocha': {'node-option': 'conditions=source'}})
    assert result['entries']
    assert targets(projected) == {'example.adapt'}


def test_explicit_null_export_blocks_outer_default(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (x: unknown) => x;\n',
        'export const adapt = (x: unknown) => [x];\n',
        'import {adapt} from "example"; adapt(1);',
        package={'name': 'example', 'exports': {'.': {
            'source': None, 'default': './src/impl.ts'}},
            'mocha': {'node-option': 'conditions=source'}})
    assert not result['entries']
    assert not targets(projected)


def test_source_condition_without_its_configuration_is_not_inferred(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export const adapt = (input: unknown) => input;\n',
        'export const adapt = (input: unknown) => [input];\n',
        'import {adapt} from "example"; adapt(1);',
        package={'name': 'example', 'exports': {'.': {'source': './src/impl.ts',
                                                    'default': './out/impl.js'}}})
    assert not result['entries']
    assert not targets(projected)


def test_deleting_neighbor_function_does_not_change_unchanged_callables(tmp_path):
    result, _, projected = experiment(tmp_path,
        'const removed = (x: unknown) => [x];\nexport const adapt = (x: unknown) => x;\n',
        'export const adapt = (x: unknown) => x;\n',
        'import {adapt} from "../src/impl.ts"; adapt(1);')
    assert not result['changed_callables']
    assert not targets(projected)


def test_deleting_statement_inside_callable_preserves_changed_entry(tmp_path):
    result, _, projected = experiment(tmp_path,
        'export function adapt(x: unknown) {\n console.log(x);\n return x;\n}\n',
        'export function adapt(x: unknown) {\n return x;\n}\n',
        'import {adapt} from "../src/impl.ts"; adapt(1);')
    assert result['changed_callables']
    assert targets(projected) == {'../src/impl.ts.adapt'}
