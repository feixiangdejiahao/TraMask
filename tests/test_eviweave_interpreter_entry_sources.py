"""Script locators retain source candidates without claiming dynamic identity."""
import hashlib
from pathlib import Path
import subprocess
import sys

from eviweave.source_recovery import interpreter_entry_sources


def example(tmp_path):
    script = tmp_path / 'check'
    script.write_text(f'#!{sys.executable}\nprint("example")\n')
    script.chmod(0o755)
    assert subprocess.run([str(script)], text=True, capture_output=True, check=True).stdout == 'example\n'
    image_path = Path(sys.executable).resolve()
    image = {'path': str(image_path), 'sha256': hashlib.sha256(image_path.read_bytes()).hexdigest()}
    catalog = [{'id': 'first', 'path': str(script)}]
    versions = {'first': {'path': str(script), 'sha256': hashlib.sha256(script.read_bytes()).hexdigest()}}
    execution = {'argv': [str(script)], 'cwd': str(tmp_path),
                 'executable_version': image, 'build_execution': False}
    return script, catalog, versions, execution


def test_exact_real_script_entry_and_relative_locator(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    execution['argv'] = ['./check']
    result = interpreter_entry_sources(catalog, versions, {'run': execution})
    assert result['sources'] == ['first']
    assert result['entries'] == [{'execution': 'run', 'request': None, 'path': str(script), 'sources': ['first'],
        'basis': 'exact_argv_entry_path', 'historical_implementation_version': 'unresolved',
        'dynamic_execution_claim': False}]


def test_basename_keeps_both_captured_versions_without_guessing_PATH(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    old = script.read_bytes()
    script.write_text(f'#!{sys.executable}\nprint("changed")\n')
    assert script.read_bytes() != old
    catalog.append({'id': 'second', 'path': str(script)})
    versions['second'] = {'path': str(script), 'sha256': hashlib.sha256(script.read_bytes()).hexdigest()}
    execution['argv'] = ['check']
    result = interpreter_entry_sources(catalog, versions, {'run': execution})
    assert result['sources'] == ['first', 'second']
    assert result['entries'][0]['basis'] == 'unique_captured_entry_basename_PATH_unproven'
    assert result['entries'][0]['historical_implementation_version'] == 'unresolved'


def test_ambiguous_basename_does_not_choose_one_directory(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    another = tmp_path / 'other' / script.name
    another.parent.mkdir()
    another.write_bytes(script.read_bytes())
    catalog.append({'id': 'other', 'path': str(another)})
    versions['other'] = {'path': str(another), 'sha256': versions['first']['sha256']}
    execution['argv'] = ['check']
    result = interpreter_entry_sources(catalog, versions, {'run': execution})
    assert not result['sources']
    assert result['unresolved'][0]['reason'] == 'captured_script_entry_path_ambiguous'


def test_compiled_image_alias_and_build_are_not_source_entries(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    alias = tmp_path / 'image-alias'
    alias.symlink_to(Path(sys.executable).resolve())
    subprocess.run([str(alias), '-c', 'pass'], check=True)
    image_catalog = [{'id': 'image', 'path': str(alias)}]
    image_versions = {'image': {'path': str(alias),
                               'sha256': hashlib.sha256(alias.read_bytes()).hexdigest()}}
    image_execution = {**execution, 'argv': [str(alias), '-c', 'pass']}
    assert not interpreter_entry_sources(image_catalog, image_versions, {'run': image_execution})['sources']
    execution['build_execution'] = True
    assert not interpreter_entry_sources(catalog, versions, {'run': execution})['sources']


def test_explicit_script_can_share_the_interpreter_basename(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    renamed = tmp_path / Path(execution['executable_version']['path']).name
    script.rename(renamed)
    subprocess.run([str(renamed)], check=True, capture_output=True)
    catalog[0]['path'] = versions['first']['path'] = str(renamed)
    execution['argv'] = [str(renamed)]
    assert interpreter_entry_sources(catalog, versions, {'run': execution})['sources'] == ['first']


def test_missing_exact_path_never_uses_another_directory(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    execution['argv'] = [str(tmp_path / 'missing' / script.name)]
    result = interpreter_entry_sources(catalog, versions, {'run': execution})
    assert not result['sources']
    assert result['unresolved'][0]['reason'] == 'captured_script_entry_missing'


def test_static_launch_restores_entry_without_fabricating_an_execution(tmp_path):
    script, catalog, versions, execution = example(tmp_path)
    call = {'source': 'test-source', 'range': [10, 20]}
    request = {'argv': ['check', '-'], 'argv_call': call}
    result = interpreter_entry_sources(catalog, versions, {}, launch_requests=[request])
    assert result['sources'] == ['first']
    assert result['entries'][0]['execution'] is None
    assert result['entries'][0]['request'] == call
    request['argv'] = ['./check']
    unresolved = interpreter_entry_sources(catalog, versions, {}, launch_requests=[request])
    assert not unresolved['sources']
    assert unresolved['unresolved'][0]['reason'] == 'static_launch_working_directory_unresolved'
