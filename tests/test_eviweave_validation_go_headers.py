import json
import os
import subprocess

import pytest

from eviweave.anchors import _parser
from eviweave.validation_programs import recover_validation_programs


@pytest.mark.parametrize(('header', 'active'), [
    (b'//go:build material_header\n\n', True),
    (b'// +build material_header\n\n', True),
    (b'//go:build material_header\n// +build material_header\n\n', True),
    (b'//+build material_header\n// package documentation\n\n', True),
    (b'//go:build material_header\r\n// +build material_header\r\n\r\n', True),
    (b'// +build material_header\n/* documentation */\n\n', False),
    (b'/* Copyright unrelated license */\n// +build material_header\n\n', False),
    (b'/* license */ //go:build material_header\n\n', False),
])
def test_go_build_constraints_keep_real_selection_and_source_blank_line(tmp_path, header, active):
    body = b'func TestChosen(t *testing.T) { t.Log("chosen") }'
    raw = (b'// Copyright unrelated license\n\n' + header + b'package header\n'
           b'import "testing"\n' + body + b'\n'
           b'func TestOther(t *testing.T) { t.Fatal("unrelated") }\n')
    start = raw.index(body)
    result = recover_validation_programs([{
        'id': 'chosen', 'source': 'historical', 'name': 'TestChosen',
        'start': start, 'end': start + len(body), 'kind': 'formal_test',
        'execution_actions': []}], {'historical': {'path': '/app/header_test.go', 'raw': raw}})
    program, = result['programs']
    assert b'\n'.join(raw[a:b] for a, b in program['ranges']).decode() == program['text']
    assert not _parser('.go').parse(program['text'].encode()).root_node.has_error
    assert 'Copyright' not in program['text'] and 'TestOther' not in program['text']
    assert ('material_header' in program['text']) == active and result['unresolved'] == []
    assert program['source'] == 'historical' and program['body_range'] == [start, start + len(body)]
    assert program['execution_actions'] == []

    (tmp_path / 'go.mod').write_text('module example.org/header\n\ngo 1.18\n')
    (tmp_path / 'base.go').write_text('package header\n')
    target = tmp_path / 'header_test.go'
    env = {**os.environ, 'GOPROXY': 'off', 'GOTOOLCHAIN': 'local',
           'GOCACHE': str(tmp_path / 'go-cache'), 'GOFLAGS': ''}
    selections = []
    for text in (raw, program['text'].encode()):
        target.write_bytes(text)
        views = []
        for tags in ([], ['-tags=material_header']):
            listed = subprocess.run(['go', 'list', '-json', *tags, '.'],
                                    cwd=tmp_path, env=env, check=True, capture_output=True, text=True)
            package = json.loads(listed.stdout)
            views.append((package.get('TestGoFiles', []), package.get('IgnoredGoFiles', [])))
        selections.append(views)
    assert selections[0] == selections[1]
    assert selections[0][0] == (([], ['header_test.go']) if active else (['header_test.go'], []))
    assert selections[0][1] == (['header_test.go'], [])


def test_go_source_fragment_keeps_constraint_without_assuming_package_or_execution():
    body = b'func TestChosen() {}'
    raw = b'//go:build material_header\n\n' + body
    start = raw.index(body)
    assert not _parser('.go').parse(raw).root_node.has_error
    result = recover_validation_programs([{
        'id': 'chosen', 'source': 'historical-fragment', 'name': 'TestChosen',
        'start': start, 'end': len(raw), 'kind': 'formal_test', 'execution_actions': []}], {
        'historical-fragment': {'path': '/app/fragment_test.go', 'raw': raw}})
    program, = result['programs']
    assert 'go:build material_header' in program['text'] and body.decode() in program['text']
    assert b'\n'.join(raw[a:b] for a, b in program['ranges']).decode() == program['text']
    assert program['source'] == 'historical-fragment'
    assert program['body_range'] == [start, len(raw)] and program['execution_actions'] == []
