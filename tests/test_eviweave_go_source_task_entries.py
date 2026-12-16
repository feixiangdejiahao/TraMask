import hashlib
import subprocess

from eviweave.program_ranking import public_guidance
from eviweave.program_search import program_profile
from eviweave.source_task_entries import source_task_entries
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_programs import recover_validation_programs

HELPER = '''package probe_test
import (
 "testing"
 e "example.org/probe/engine"
)
func consume(t *testing.T, input string, expected string) {
 got := execute(input)
 if got != expected { t.Fatal(got) }
}
func execute(input string) string {
 c := e.NewCompiler()
 return c.Compile(input)
}
'''


def experiment(tmp_path, helper=HELPER, body=None):
    engine = '''package engine
type Compiler struct{}
func NewCompiler() *Compiler { return &Compiler{} }
func (c *Compiler) Compile(input string) string { return input }
'''
    body = body or 'func TestProbe(t *testing.T) { consume(t, "nested input", "wanted") }'
    texts = {'engine/engine.go': engine, 'go.mod': 'module example.org/probe\n',
        'helper_test.go': helper, 'consumer_test.go': 'package probe_test\nimport "testing"\n' + body + '\n',
        'foreign/engine.go': engine}
    for relative, text in texts.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    texts['engine/engine.go'] = engine.replace('return input', 'return "[" + input + "]"')
    (tmp_path / 'engine/engine.go').write_text(texts['engine/engine.go'])
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {relative: {'path': str(tmp_path / relative), 'text': text,
                         'sha256': hashlib.sha256(text.encode()).hexdigest()}
               for relative, text in texts.items()}
    raw_sources = {sid: {'path': row['path'], 'raw': row['text'].encode()} for sid, row in sources.items()
                   if row['path'].endswith('.go')}
    start = sources['consumer_test.go']['text'].index(body)
    recovery = recover_validation_programs([{'id': 'entry', 'source': 'consumer_test.go',
        'name': 'TestProbe', 'kind': 'formal_test', 'start': start, 'end': start + len(body),
        'execution_actions': []}], raw_sources)
    program, = recovery['programs']
    assert not recovery['unresolved']
    return sources, program, patch


def select(sources, program, patch):
    submitted = {row['path']: row['sha256'] for row in sources.values()}
    analysis = program_profile(program)
    result = source_task_entries([program], [analysis], patch, sources, submitted)
    guidance = public_guidance('Preserve input relationships.', patch)
    prepared = prepare_port_sources([program], [analysis], guidance, task_entries=result['entries'])
    projection = project_material_ports([program], [analysis], guidance, prepared=prepared)
    return result, {target for rows in projection['programs'][0].values() for row in rows for target in row['targets']}


def test_go_checker_input_does_not_invoke_the_calls_in_its_source(tmp_path):
    sources, program, patch = experiment(tmp_path)
    program['kind'] = 'validation_input'
    original_text = program['text']
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets
    assert program['text'] == original_text
    assert any(issue['reason'] == 'input_source_requires_its_consumer_task_entry'
               and issue['program'] == program['id'] for issue in result['unresolved'])


def test_cross_file_helper_retains_actuals_and_bound_receiver_path(tmp_path):
    sources, program, patch = experiment(tmp_path)
    assert program['parts'] and 'func consume' not in program['text']
    result, targets = select(sources, program, patch)
    assert targets == {'consume'}
    entry, = result['entries'][program['id']]
    receipt, = entry['receipts']
    assert [row['name'] for row in receipt['source_path']] == ['consume', 'execute', 'Compile']
    assert receipt['source_path'][-1]['owner'] == 'Compiler'
    assert receipt['arguments'][1]['actuals'][0]['text'] == '"nested input"'
    assert receipt['arguments'][1]['formal']['source'] == 'helper_test.go'
    assert receipt['source_path'][1]['import_binding'][0]['basis'] == 'submitted_go_module_path'


def test_same_named_foreign_compile_method_is_not_a_task_entry(tmp_path):
    sources, program, patch = experiment(tmp_path, HELPER.replace('probe/engine', 'probe/foreign'))
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets


def test_missing_helper_material_does_not_borrow_another_source_body(tmp_path):
    sources, program, patch = experiment(tmp_path)
    program['parts'] = []
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets
    assert any(row['reason'] == 'bound_helper_declaration_not_in_material' for row in result['unresolved'])


def test_uncalled_helper_closure_does_not_establish_production_consumer(tmp_path):
    helper = HELPER.replace('return c.Compile(input)', '_ = func() string { return c.Compile(input) }; return input')
    sources, program, patch = experiment(tmp_path, helper)
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets


def test_helper_uses_its_bound_historical_source_instead_of_latest_path(tmp_path):
    sources, program, patch = experiment(tmp_path, HELPER.replace('probe/engine', 'probe/foreign'))
    latest = {**sources['helper_test.go'], 'text': HELPER,
              'sha256': hashlib.sha256(HELPER.encode()).hexdigest()}
    sources['latest_helper'] = latest
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets


def test_local_helper_name_shadow_does_not_bind_external_test_helper(tmp_path):
    sources, program, patch = experiment(tmp_path, body=(
        'func TestProbe(t *testing.T) { consume := func(*testing.T, string, string) {}; '
        'consume(t, "nested input", "wanted") }'))
    result, targets = select(sources, program, patch)
    assert not result['entries'] and not targets


def test_unbound_generic_receiver_does_not_enter_plain_local_helper_call_fallback(tmp_path):
    helper = HELPER.replace('got := execute(input)', '_ = e.Uncaptured[int]().Value(); got := execute(input)')
    sources, program, patch = experiment(tmp_path, helper)
    result, targets = select(sources, program, patch)
    assert targets == {'consume'}
    assert result['entries'][program['id']][0]['receipts'][0]['source_path'][-1]['name'] == 'Compile'
