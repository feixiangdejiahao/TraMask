"""Real executions recover exact consumed inputs and external read sources."""
import gzip
import json
import shlex
import sys
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.blobs import BlobStore
from eviweave.material_io import read_material_programs
from eviweave.trace_guest import execute
from eviweave.trajectory import Trajectory, read_trace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from recover_validation_programs import recover_case


def recorded_example(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    inventory = tmp_path / 'inventory'
    inventory.mkdir()
    store = BlobStore(inventory / 'blobs')
    store.create()
    dependency = tmp_path / 'dependency.custom'
    dependency.write_text('external decoder declares an operand stack\n')
    files = {
        'consumer.c': ('#include <stdio.h>\nint main(int n, char **v) {\n'
                       'FILE *f = fopen(n > 1 ? v[1] : "implicit.opaque", "r"); if (!f) return 2;\n'
                       'int c; while ((c = fgetc(f)) != EOF) putchar(c);\n'
                       'fclose(f); return 0; }\n'),
        'case.opaque': 'obsolete version never consumed\n',
        'never.opaque': 'mentioned in argv but never read\n',
        'fixture_a.go': ('package p\nimport sample "math"\n// Alpha uses [sample.Sin].\n'
                         'type Alpha struct{ Count int }\n'),
        'fixture_b.go': ('package p\nimport sample "math"\n// Beta uses [sample.Pi].\n'
                         'type Beta struct{ Label string }\n'),
        'fixture_other.go': 'package p\n// Gamma uses [Gamma.Flag].\ntype Gamma struct{ Flag bool }\n',
        'package.json': '{"name":"real-example","exports":"./consumer.c"}\n'}
    initial = []
    for name, text in files.items():
        (repo / name).write_text(text)
        initial.append({'kind': 'file', 'path': '/app/' + name, 'sha256': store.put(text.encode())})
    graph = Trajectory(inventory)
    graph.start({'files': initial})
    commands = [
        'cc consumer.c -o consumer',
        "printf 'custom syntax: {x: a = 50} := {x: undefined}\\n' >case.opaque; ./consumer case.opaque never.opaque",
        'sed -n 1p ' + shlex.quote(str(dependency)),
        "printf '\\000\\377\\200' >binary.payload; ./consumer binary.payload",
        'cat consumer.c >/dev/null; cp /bin/cat external-tool; ./external-tool case.opaque',
        "printf 'implicit consumer input\\n' >implicit.opaque; ./consumer",
        './consumer fixture_a.go; ./consumer fixture_b.go',
        'cc consumer.c -o other-consumer; ./other-consumer fixture_other.go',
        "bash -c 'exec -a alternate-a ./consumer fixture_a.go'; bash -c 'exec -a alternate-b ./consumer fixture_b.go'"]
    for number, command in enumerate(commands):
        call = tmp_path / 'calls' / str(number)
        call.mkdir(parents=True)
        (call / 'command.sh').write_text(command)
        write_json(call / 'archived_expected.json', {'output': ''})
        result = execute({'root': str(repo), 'workdir': str(repo), 'command': command,
                          'env': {}, 'output': str(call / 'output.bin'),
                          'trace_directory': str(call / 'trace'), 'timeout': 20}, BlobStore)
        assert result['returncode'] == 0
        result['trace'] = str(call / 'trace')
        graph.add_action({'id': 's' + str(number), 'command': command, 'expected': {'output': ''}},
                         result, read_trace(result))
    final = [{'kind': 'file', 'path': '/app/' + path.name, 'sha256': store.put(path.read_bytes())}
             for path in repo.iterdir()]
    trajectory = graph.finish({'files': final})
    build_objects = {row['path'] for row in trajectory['materials'].values()
                     if row['kind'] == 'file' and row['path'].endswith('.o') and row['producer'] is not None}
    assert build_objects, 'The real compiler emitted intermediate objects'
    paths = {'/app/' + name for name in files} | {
        str(dependency), '/app/binary.payload', '/app/implicit.opaque'} | build_objects
    versions = sorted({(row['path'], row['sha256']) for row in trajectory['materials'].values()
                       if row['kind'] == 'file' and row['path'] in paths})
    manifest = inventory / 'manifest.json'
    write_json(manifest, {'source_versions': [{'path': path, 'sha256': sha} for path, sha in versions]})
    catalog = [{'id': str(manifest) + '#/source_versions/' + str(number),
                'path': path, 'authored': path in {
                    '/app/case.opaque', '/app/binary.payload', '/app/implicit.opaque',
                    '/app/fixture_a.go', '/app/fixture_b.go', '/app/fixture_other.go'},
                'origin': {'source': str(manifest) + '#/source_versions/' + str(number)}}
               for number, (path, _) in enumerate(versions)]
    with gzip.open(inventory / 'source_catalog.json.gz', 'wt') as stream:
        json.dump(catalog, stream)
    write_json(inventory / 'carriers.json', [])
    write_json(inventory / 'index_summary.json', {'manifest': str(manifest)})
    out = tmp_path / 'recovery'
    summary = recover_case('example', str(inventory), out, '/app')
    target = out / 'cases/example'
    with gzip.open(target / 'sources.json.gz', 'rt') as stream:
        sources = json.load(stream)
    programs, _ = read_material_programs(target)
    program = next(program for program in programs if program['path'] == '/app/case.opaque')
    assert summary['restored_consumed_input_carriers'] == 6
    assert program['text'] == 'custom syntax: {x: a = 50} := {x: undefined}\n'
    assert program['parse_status'] == 'unresolved'
    assert program['parse_reason'] == 'unsupported_source_format'
    assert program['execution_actions'] == ['s1']
    assert len(program['execution_refs']) == 1
    assert {source['path'] for source in sources.values()} == {
        '/app/consumer.c', '/app/case.opaque', '/app/package.json', '/app/implicit.opaque',
        '/app/fixture_a.go', '/app/fixture_b.go', '/app/fixture_other.go', str(dependency)}
    with gzip.open(target / 'observed_executions.json.gz', 'rt') as stream:
        executions = json.load(stream)
    consumer = next(executions[ref] for ref in program['execution_refs']
                    if executions[ref]['argv'][0] == './consumer')
    assert consumer['repository_linked']
    assert consumer['executable_version']['path'] == '/app/consumer'
    assert consumer['executable_version']['material'] == consumer['executable_material']
    assert consumer['executable_version']['sha256'] == next(
        row['sha256'] for row in final if row['path'] == '/app/consumer')
    assert consumer['executable_producer_action'] == 's0'
    assert '/app/consumer.c' in {sources[sid]['path'] for sid in consumer['producer_repository_sources']}
    assert any(event['argv'][0] == 'sed' and not event['repository_linked']
               for event in executions.values())
    assert any(event['argv'][0] == './external-tool' and not event['repository_linked']
               for event in executions.values()), 'A sibling source read cannot make an installed tool project-built'
    implicit = next(program for program in programs if program['path'] == '/app/implicit.opaque')
    assert implicit['execution_refs']
    assert any(binding['source'] == implicit['source'] and not binding['argument_bindings']
               for ref in implicit['execution_refs'] for binding in executions[ref]['input_bindings'])
    excluded = json.loads((target / 'excluded_build_sources.json').read_text())
    assert excluded
    assert {row['path'] for row in catalog if row['id'] in excluded} <= build_objects
    binary, = json.loads((target / 'unparsed_sources.json').read_text())
    assert binary['path'] == '/app/binary.payload'
    assert (target / binary['raw_artifact']).read_bytes() == b'\0\xff\x80'
    assert binary['carrier_ids']
    assert all('obsolete version' not in source['text'] for source in sources.values())
    assert {row['reason'] for row in json.loads((target / 'unresolved.json').read_text())['agent']} == {
        'unsupported_source_format', 'source_not_utf8'}
    return target, trajectory


def test_real_built_consumer_and_external_reader_recover_only_consumed_versions(tmp_path):
    recorded_example(tmp_path)
