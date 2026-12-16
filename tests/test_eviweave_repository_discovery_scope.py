"""Discovery scope does not remove an actually imported external helper."""
import subprocess

from eviweave.validation_programs import repository_test_programs


def test_real_external_helper_remains_bound_without_registering_its_tests(tmp_path):
    app, dependency = tmp_path / 'app', tmp_path / 'dependency'
    app.mkdir()
    dependency.mkdir()
    entry = app / 'test.mjs'
    helper = dependency / 'helper.mjs'
    entry.write_text(
        'import { supply } from "../dependency/helper.mjs";\n'
        'function it(name, run) { run(); }\n'
        'it("project input", () => { if (supply() !== 7) throw Error("wrong value"); });\n')
    helper.write_text(
        'export function supply() { return 7; }\n'
        'function it(name, run) { run(); }\n'
        'it("dependency test", () => { if (supply() !== 7) throw Error("wrong dependency"); });\n')
    subprocess.run(['node', str(entry)], check=True, capture_output=True)
    sources = {'entry': {'path': str(entry), 'raw': entry.read_bytes()},
               'helper': {'path': str(helper), 'raw': helper.read_bytes()}}
    unbounded = repository_test_programs(sources)
    assert {program['source'] for program in unbounded['programs']} == {'entry', 'helper'}
    scoped = repository_test_programs(sources, discovery_sources=['entry'])
    program, = scoped['programs']
    assert program['source'] == 'entry'
    part, = program['parts']
    assert part['source'] == 'helper'
    material = b'\n'.join(sources['helper']['raw'][start:end] for start, end in part['ranges'])
    assert b'function supply() { return 7; }' in material
    assert b'dependency test' not in material
    assert scoped['unresolved'] == []
