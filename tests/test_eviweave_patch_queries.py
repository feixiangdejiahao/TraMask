"""Patch queries retain deleted/renamed interfaces from their actual versions."""
import subprocess

from eviweave.anchors import edited_version_lines, parse_source
from eviweave.pre_slice_queries import public_rules


def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], check=True, capture_output=True).stdout.decode()


def test_deleting_function_does_not_assign_its_change_to_the_next_function(tmp_path):
    git(tmp_path, 'init', '-q')
    old = b'def removed_api():\n    return 1\n\ndef retained_api():\n    return 2\n'
    file = tmp_path / 'api.py'
    file.write_bytes(old)
    git(tmp_path, 'add', '.')
    git(tmp_path, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
    file.write_bytes(b'def retained_api():\n    return 2\n')
    before, after = edited_version_lines(git(tmp_path, 'diff'))
    assert before == {'api.py': {1, 2, 3}} and after == {}
    rules = public_rules('', before, [('api.py', old, parse_source('api.py', old))], [], family=False)
    assert 'removed_api' in rules['calls']
    assert 'retained_api' not in rules['calls']


def test_git_quoted_path_and_b_directory_are_not_lost(tmp_path):
    git(tmp_path, 'init', '-q')
    file = tmp_path / 'b' / '名字.py'
    file.parent.mkdir()
    file.write_text('def old_api():\n    return 1\n')
    git(tmp_path, 'add', '.')
    git(tmp_path, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
    file.write_text('def new_api():\n    return 2\n')
    before, after = edited_version_lines(git(tmp_path, 'diff'))
    assert before == {'b/名字.py': {1, 2}}
    assert after == {'b/名字.py': {1, 2}}


def test_assigned_functions_are_patch_entry_declarations():
    for path, raw, expected in [
        ('api.ts', b'export const transform = (value) => {\n return value + 2;\n};', 'transform'),
        ('api.js', b'client.parse = function(value) {\n return value + 2;\n};', 'parse'),
        ('api.py', b'transform = lambda value: value + 2\n', 'transform'),
    ]:
        parsed = parse_source(path, raw)
        rules = public_rules('', {path: {2 if path != 'api.py' else 1}},
                             [(path, raw, parsed)], [], family=False)
        assert expected in rules['calls']
