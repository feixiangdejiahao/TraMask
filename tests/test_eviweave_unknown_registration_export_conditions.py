"""Unknown registration status preserves declared Mocha export conditions."""
import hashlib
import json
import subprocess

from eviweave.program_search import program_profile
from eviweave.source_task_entries import source_task_entries
from eviweave.validation_programs import repository_test_programs


def test_real_conditional_leaf_keeps_its_source_bound_mocha_export_configuration(tmp_path):
    before = 'export function patchPoint(value){return value;}\n'
    after = 'export function patchPoint(value){return "["+value+"]";}\n'
    test = ('import {patchPoint} from "example";\n'
            'const unknownFrame=body=>body();const it=(name,body)=>body();\n'
            'unknownFrame(()=>{it("conditional",()=>{'
            'console.log(JSON.stringify([patchPoint("input")]));});});\n')
    texts = {'package.json': json.dumps({'name': 'example', 'type': 'module',
        'exports': {'.': {'source': './src/impl.js', 'default': './dist/impl.js'}},
        'mocha': {'node-option': 'conditions=source'}}),
        'src/impl.js': before, 'dist/impl.js': before, 'test/probe.test.js': test}
    for name, text in texts.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    subprocess.run(['git', '-C', str(tmp_path), 'add', '.'], check=True)
    (tmp_path / 'src/impl.js').write_text(after)
    texts['src/impl.js'] = after
    patch = subprocess.check_output(['git', '-C', str(tmp_path), 'diff', '--full-index'], text=True)
    sources = {name: {'path': str(tmp_path / name), 'text': text,
                     'sha256': hashlib.sha256(text.encode()).hexdigest()} for name, text in texts.items()}
    result = repository_test_programs({name: {'path': row['path'], 'raw': row['text'].encode()}
                                      for name, row in sources.items()}, discovery_sources=['test/probe.test.js'])
    program, = result['programs']
    assert program['kind'] == 'registration_unknown'
    assert program['registration_status'] == 'unknown'
    submitted = {row['path']: row['sha256'] for row in sources.values()}
    entries = source_task_entries([program], [program_profile(program)], patch, sources, submitted)
    assert program['id'] in entries['entries']
    receipt = entries['entries'][program['id']][0]['receipts'][0]
    assert receipt['module_conditions']['conditions'] == ('source',)
    assert receipt['module_conditions']['sha256'] == sources['package.json']['sha256']
    assert receipt['source_path'][0]['path'] == sources['src/impl.js']['path']
    assert program['registration_status'] == 'unknown'
    observed = []
    for options in (['--conditions=source'], []):
        completed = subprocess.run(['node', *options, 'test/probe.test.js'], cwd=tmp_path,
            check=True, capture_output=True, text=True)
        observed.append(json.loads(completed.stdout))
    assert observed == [['[input]'], ['input']]
