import hashlib
import json
import math
import subprocess

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.source_target_budgets import source_target_budget_groups, _JavaScriptExports, _nodes, _terminal
from eviweave.source_task_entries import source_task_entries
from eviweave.uniform_material_selection import project_material_ports, rank_uniform_materials
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_programs import recover_validation_programs
from test_eviweave_uniform_material_selection import program as simple_program, projected


def row(path, text):
    return {'path': path, 'text': text, 'sha256': hashlib.sha256(text.encode()).hexdigest()}


def project(programs, sources, patch, issue):
    submitted = {value['path']: value['sha256'] for value in sources.values()}
    analyses = [program_profile(p, collect_material_facts=True) for p in programs]
    entries = source_task_entries(programs, analyses, patch, sources, submitted)
    guidance = public_guidance(issue, patch)
    direct = project_material_ports(programs, analyses, guidance, prepared=prepare_port_sources(
        programs, analyses, guidance))
    projection = project_material_ports(programs, analyses, guidance, prepared=prepare_port_sources(
        programs, analyses, guidance, task_entries=entries['entries']))
    groups = source_target_budget_groups(programs, projection, direct, entries, sources, submitted)
    return projection, groups


def js_experiment(tmp_path, count=2):
    library = 'export class Work { constructor(value) { this.value = value } }\n'
    wrappers = "import {Work} from './library.js';\n" + '\n'.join(
        f'export function forward{i}(value) {{ return new Work(value); }}' for i in range(count)) + '\n'
    texts = {'library.js': library, 'wrapper.js': wrappers}
    for name, text in texts.items():
        (tmp_path / name).write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    texts['wrapper.js'] = wrappers.replace('return new Work(value)', 'return new Work(value + 1)')
    (tmp_path / 'wrapper.js').write_text(texts['wrapper.js'])
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {name: row(str(tmp_path / name), text) for name, text in texts.items()}
    programs = []
    for name, text in [('direct', "import {Work} from './library.js';\nconst result = new Work(1); console.log(result);\n"), *(
            (f'caller{i}', f"import {{forward{i}}} from './wrapper.js';\nconst result = forward{i}(2); console.log(result);\n") for i in range(count))]:
        programs.append({'id': name, 'path': str(tmp_path / f'{name}.js'), 'text': text,
                         'source': name, 'name': '<program>', 'kind': 'direct_script',
                         'ranges': [[0, len(text.encode())]], 'body_range': [0, len(text.encode())],
                         'parts': [], 'helper_dependencies': []})
        sources[name] = row(programs[-1]['path'], text)
    return programs, sources, patch


def test_real_imported_constructor_forwarders_share_one_existing_budget(tmp_path):
    programs, sources, patch = js_experiment(tmp_path, count=4)
    projection, groups = project(programs, sources, patch, 'Support `Work`.')
    assert groups['summary']['helper_targets'] == 4
    assert groups['summary']['projected_budget_groups'] == 1
    assert len(groups['witnesses']) == 4
    ranked = rank_uniform_materials(programs, list(range(len(programs))), [], projection,
        relation_unit='context_pair', budget=10, target_budget_groups=groups['groups'])
    assert ranked['summary']['targets'] == 5
    assert ranked['summary']['target_budget_groups'] == 1
    assert ranked['summary']['objective'] == 1
    assert {receipt['target'] for evidence in ranked['evidence'] for receipt in evidence['new_relations']} == set(groups['groups'])


def test_explicit_identity_budgets_preserve_original_choices_and_facts(tmp_path):
    programs, sources, patch = js_experiment(tmp_path)
    projection, groups = project(programs, sources, patch, 'Support `Work`.')
    args = (programs, list(range(len(programs))), [], projection)
    original = rank_uniform_materials(*args, relation_unit='context_pair', budget=2)
    assert rank_uniform_materials(*args, relation_unit='context_pair', budget=2, target_budget_groups=None) == original
    identity = rank_uniform_materials(*args, relation_unit='context_pair', budget=2,
        target_budget_groups={target: ('identity', target) for target in groups['groups']})
    assert identity['summary'].pop('target_budget_groups') == len(groups['groups'])
    assert identity == original


def test_terminal_identity_retains_nominal_source_version():
    first = {'path': '/app/lib.go', 'sha256': 'first', 'package': ['/app', 'p'],
             'owner': 'Engine', 'name': 'Run', 'range': [0, 40]}
    assert _terminal(first) != _terminal({**first, 'sha256': 'second'})
    assert _terminal(first) != _terminal({**first, 'path': '/other/lib.go'})


def test_public_export_binding_keeps_same_path_different_source_versions_distinct():
    caller = {'path': '/app/caller.js', 'kind': 'direct_script',
              'text': "import {Work} from './library.js'; new Work(1);"}
    anchors = []
    for value in ['1', '2']:
        source = row('/app/library.js', 'export class Work { value = ' + value + '; }')
        bindings = _JavaScriptExports({'library': source}, {source['path']: source['sha256']})
        _, root, _, _ = bindings.parse(caller['path'], caller['text'])
        call, = [node for node in root.named_children[-1].named_children if node.type == 'new_expression']
        anchor, reason = bindings.reference(caller, call)
        assert reason is None
        absolute = {**caller, 'text': caller['text'].replace('./library.js', '/app/library.js')}
        _, absolute_root, _, _ = bindings.parse(absolute['path'], absolute['text'])
        absolute_call, = [node for node in absolute_root.named_children[-1].named_children
                          if node.type == 'new_expression']
        absolute_anchor, absolute_reason = bindings.reference(absolute, absolute_call)
        assert absolute_reason is None and absolute_anchor == anchor
        anchors.append(anchor)
    assert anchors[0][1] == anchors[1][1]
    assert anchors[0][2] != anchors[1][2]
    assert anchors[0] != anchors[1]


def test_uninvoked_constructor_closure_does_not_inherit_public_budget(tmp_path):
    programs, sources, patch = js_experiment(tmp_path, count=1)
    source = sources['wrapper.js']
    text = source['text'].replace('return new Work(value + 1);',
        'const dormant = () => new Work(value + 1); return value;')
    sources['wrapper.js'] = row(source['path'], text)
    (tmp_path / 'wrapper.js').write_text(text)
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    projection, groups = project(programs, sources, patch, 'Support `Work`.')
    assert groups['summary']['projected_budget_groups'] == 2
    assert not groups['witnesses']
    assert groups['unknown'][0]['reason'] == 'no_bound_existing_public_export_on_source_path'


def conditional_exports_fixture(*, both_environments):
    config_path = '/app/package.json' if both_environments else '/app/test/package.json'
    sources = {
        'api_package': row('/app/api/package.json', json.dumps({'name': 'api',
            'exports': {'development': './src.js', 'default': './dist.js'}})),
        'src': row('/app/api/src.js', 'export class Work {}'),
        'dist': row('/app/api/dist.js', 'export class Work {}'),
        'config': row(config_path, json.dumps({'mocha': {'node-option': ['conditions=development']}})),
        'wrapper': row('/app/wrapper.js', "import {Work} from 'api'; "
                       'export function forward(value) { return new Work(value); }'),
    }
    condition = {'path': config_path, 'sha256': sources['config']['sha256'],
                 'field': 'mocha.node-option', 'conditions': ['development']}
    programs = [
        {'id': 'dist', 'path': '/app/direct.js', 'kind': 'direct_script',
         'text': "import {Work as DistWork} from 'api'; new DistWork(1);"},
        {'id': 'caller_dev', 'path': '/app/test/caller.js', 'kind': 'formal_test',
         'text': "import {forward} from '../wrapper.js'; forward(1);"},
    ]
    if both_environments:
        programs.extend([
            {'id': 'dev', 'path': '/app/direct.test.js', 'kind': 'formal_test',
             'text': "import {Work as DevWork} from 'api'; new DevWork(1);"},
            {'id': 'caller_dist', 'path': '/app/caller.js', 'kind': 'direct_script',
             'text': "import {forward} from './wrapper.js'; forward(1);"},
        ])
    submitted = {value['path']: value['sha256'] for value in sources.values()}
    exports = _JavaScriptExports(sources, submitted)
    _, root, _, _ = exports.parse('/app/wrapper.js', sources['wrapper']['text'])
    function, = [node for node in _nodes(root) if node.type == 'function_declaration']
    station = {'path': '/app/wrapper.js', 'sha256': sources['wrapper']['sha256'],
               'range': [function.start_byte, function.end_byte], 'name': 'forward'}
    entries, operations, direct = {}, [], []
    for program in programs:
        if program['id'].startswith('caller'):
            entries[program['id']] = [{'api': 'forward', 'profile': 0, 'receipts': [{
                'source_path': [station], 'module_conditions': condition if program['kind'] == 'formal_test' else None}]}]
            operations.append({'forward': [{'targets': ['forward']}]})
            direct.append({})
        else:
            api = 'DevWork' if program['id'] == 'dev' else 'DistWork'
            _, root, _, _ = exports.parse(program['path'], program['text'])
            call, = [node for node in _nodes(root) if node.type == 'new_expression']
            operation = {api: [{'targets': [api], 'receipt': {
                'operation_ranges': [[call.start_byte, call.end_byte]]}}]}
            operations.append(operation)
            direct.append(operation)
    task_entries = {'entries': entries, 'changed_callables': [], 'unresolved': []}
    return programs, {'programs': operations}, {'programs': direct}, task_entries, sources, submitted


def test_source_station_inherits_recorded_caller_conditions_outside_test_directory():
    args = conditional_exports_fixture(both_environments=False)
    result = source_target_budget_groups(*args)
    assert result['groups']['forward'] != result['groups']['DistWork']
    assert not result['witnesses']
    assert result['unknown'][0]['reason'] == 'no_bound_existing_public_export_on_source_path'


def test_same_station_in_two_environments_keeps_all_owners_without_order_dependence():
    programs, projection, direct, entries, sources, submitted = conditional_exports_fixture(both_environments=True)
    result = source_target_budget_groups(programs, projection, direct, entries, sources, submitted)
    reverse = {**entries, 'entries': dict(reversed(entries['entries'].items()))}
    other = source_target_budget_groups(programs, projection, direct, reverse, sources, submitted)
    assert result['groups'] == other['groups']
    assert result['groups']['forward'] not in {result['groups']['DevWork'], result['groups']['DistWork']}
    assert {tuple(row['direct_targets']) for row in result['witnesses']} == {('DevWork',), ('DistWork',)}
    assert result['unknown'] == [{'target': 'forward', 'reason': 'multiple_existing_direct_budget_owners',
                                  'direct_targets': ['DevWork', 'DistWork']}]


def test_unparseable_imported_module_keeps_its_error_and_no_export_budget_credit():
    args = list(conditional_exports_fixture(both_environments=False))
    sources = dict(args[4])
    sources['dist'] = row('/app/api/dist.js', 'export class Work {}\nexport function broken( {')
    sources['src'] = row('/app/api/src.js', 'export class Work {}\nexport function broken( {')
    args[4] = sources
    args[5] = {value['path']: value['sha256'] for value in sources.values()}
    result = source_target_budget_groups(*args)
    assert result['groups']['forward'] != result['groups']['DistWork']
    errors = [row for row in result['unknown'] if row['reason'] == 'public_export_source_parse_error']
    assert {row['path'] for row in errors} == {'/app/api/src.js', '/app/api/dist.js'}
    assert all(row['sha256'] == sources['src' if row['path'].endswith('src.js') else 'dist']['sha256']
               for row in errors)


def test_shared_partial_targets_are_added_before_the_concave_gain():
    programs = [simple_program('one()\n'), simple_program('two()\n')]
    projection = projected(programs, 'Preserve relationships.')
    relations = {
        0: [{'target': target, 'port': 'x', 'atom': ('available', 1), 'receipt': {}}
            for target in ['alpha', 'beta', 'gamma']],
        1: [{'target': 'beta', 'port': 'x', 'atom': ('available', 2), 'receipt': {}}],
    }
    result = rank_uniform_materials(programs, [0, 1], [], projection,
        unary_relations=relations, budget=1, target_budget_groups={'alpha': 'shared', 'beta': 'shared'})
    assert result['choices'][0]['a'] == 0
    assert math.isclose(result['summary']['objective'], 1 + math.sqrt(.75))


def test_grouped_background_and_selected_material_share_one_accumulator():
    programs = [simple_program('left(1)\n'), simple_program('right(2)\n')]
    projection = projected(programs, 'Support `left` and `right`.')
    result = rank_uniform_materials(programs, [0, 1], [], projection,
        relation_unit='result_frame', local_background_indices=[0], budget=1,
        target_budget_groups={'left': 'shared', 'right': 'shared'})
    assert result['choices'][0]['a'] == 1
    assert result['summary']['objective'] == 1
    assert math.isclose(result['summary']['objective_gain'], 1 - math.sqrt(.5))


def test_grouped_host_refinement_preserves_original_target_receipts():
    programs = [simple_program(name + '()\n') for name in ['one', 'two', 'three', 'first', 'second']]
    projection = projected(programs, 'Preserve relationships.')
    pairs = [{'a': a, 'b': b, 'common': [], 'bytes': size}
             for a, b, size in [(0, 3, 10), (1, 3, 20), (2, 4, 30)]]
    available = [{'alpha': [1, 2, 3], 'beta': [1, 2]},
                 {'alpha': [4], 'beta': [3, 4]},
                 {'alpha': [1, 2], 'beta': [1, 2, 5]}]
    relations = {index: [{'target': target, 'port': 'x', 'atom': ('available', atom), 'receipt': {}}
                         for target, atoms in rows.items() for atom in atoms]
                 for index, rows in enumerate(available)}
    kwargs = dict(pair_relations=relations, budget=2, reuse_supplement=False,
                  target_budget_groups={'alpha': 'shared', 'beta': 'shared'})
    control = rank_uniform_materials(programs, [0, 1, 2], pairs, projection, **kwargs)
    result = rank_uniform_materials(programs, [0, 1, 2], pairs, projection, refine_hosts=True, **kwargs)
    assert [(choice['a'], choice['b']) for choice in control['choices']] == [(0, 3), (2, 4)]
    assert [(choice['a'], choice['b']) for choice in result['choices']] == [(1, 3), (2, 4)]
    assert math.isclose(control['summary']['objective'], math.sqrt(.675))
    assert math.isclose(result['summary']['objective'], math.sqrt(.875))
    assert {relation['target'] for evidence in result['evidence']
            for relation in evidence['new_relations']} == {'alpha', 'beta'}


def test_all_go_terminals_survive_and_common_logger_does_not_join_groups(tmp_path):
    engine = '''package p
func Left(s string) string { return s }
func Right(s string) string { return s }
func Log(s string) string { return s }
'''
    tests = '''package p
import "testing"
func both(s string) string { return Left(s) + Right(s) + Log(s) }
func twin(s string) string { return Left(s) + Right(s) + Log(s) }
func left(s string) string { return Left(s) + Log(s) }
func right(s string) string { return Right(s) + Log(s) }
func TestBoth(t *testing.T) { t.Log(both("a")) }
func TestTwin(t *testing.T) { t.Log(twin("b")) }
func TestLeft(t *testing.T) { t.Log(left("a")) }
func TestRight(t *testing.T) { t.Log(right("b")) }
'''
    texts = {'engine.go': engine, 'engine_test.go': tests, 'go.mod': 'module example.org/p\n'}
    for name, text in texts.items():
        (tmp_path / name).write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    texts['engine.go'] = engine.replace('return s', 'return "!" + s')
    (tmp_path / 'engine.go').write_text(texts['engine.go'])
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {name: row(str(tmp_path / name), text) for name, text in texts.items()}
    carriers = []
    for name in ['TestBoth', 'TestTwin', 'TestLeft', 'TestRight']:
        start = tests.index('func ' + name)
        end = tests.index('\n', start)
        carriers.append({'id': name, 'source': 'engine_test.go', 'name': name, 'kind': 'formal_test',
                         'start': start, 'end': end, 'execution_actions': []})
    raw_sources = {sid: {'path': source['path'], 'raw': source['text'].encode()}
                   for sid, source in sources.items() if source['path'].endswith('.go')}
    programs = recover_validation_programs(carriers, raw_sources)['programs']
    projection, result = project(programs, sources, patch, 'Preserve relationships.')
    groups = result['groups']
    assert groups['both'] == groups['twin']
    assert groups['left'] != groups['right']
    assert groups['both'] != groups['left']
    assert {terminal[4] for terminal in groups['both'][1]} == {'Left', 'Right', 'Log'}
    assert {terminal[4] for terminal in groups['left'][1]} == {'Left', 'Log'}
    assert {terminal[4] for terminal in groups['right'][1]} == {'Right', 'Log'}
    assert result['summary']['projected_budget_groups'] == 3
