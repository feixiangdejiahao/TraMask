"""Source recovery for runtime dependencies implicit in JSX syntax."""

import pytest

from eviweave.validation_programs import repository_test_programs


def programs(raw, suffix='tsx'):
    result = repository_test_programs({'test': {'path': f'/app/view.test.{suffix}', 'raw': raw}})
    assert result['unresolved'] == []
    return {p['name']: p for p in result['programs']}


@pytest.mark.parametrize(('suffix', 'declaration'), [
    ('tsx', b"import React from 'react';"),
    ('jsx', b"import * as React from 'react';"),
    ('tsx', b"import React, {useState} from 'react';"),
])
def test_only_jsx_and_its_callers_keep_the_original_factory_import(suffix, declaration):
    source = declaration + b"""
import {render} from 'renderer';
import unused from 'elsewhere';
const view = () => <tile/>;
test('direct', () => render(<>text</>));
test('helper', () => render(view()));
test('plain', () => render('<tile/>'));
"""
    by_name = programs(source, suffix)
    for name in ('direct', 'helper'):
        program = by_name[name]
        assert program['ranges'][0] == [0, len(declaration)]
        assert program['text'].startswith(declaration.decode() + '\n')
        assert 'unused' not in program['text']
    assert 'React' not in by_name['plain']['text']
    assert 'const view' not in by_name['plain']['text']


@pytest.mark.parametrize('preamble', [
    b'',
    b"import type React from 'react';",
    b"import {type React} from 'types';",
    b"import Other from 'react';",
    b"import {React as Other} from 'library';",
])
def test_no_invented_or_type_only_factory(preamble):
    program = programs(preamble + b"\ntest('view', () => render(<tile/>));")['view']
    assert program['text'] == "test('view', () => render(<tile/>))"


def test_jsx_factory_respects_lexical_shadowing():
    program = programs(b"""
import React from 'react';
const view = React => <tile/>;
test('view', () => render(view(localRuntime)));
""")['view']
    assert 'const view' in program['text']
    assert 'import React' not in program['text']


def test_explicit_factory_uses_its_local_import_name():
    source = b"""/** @jsxRuntime classic */
/** @jsx h */
import React from 'react';
import {createElement as h} from 'preact';
test('view', () => render(<tile/>));
"""
    text = programs(source)['view']['text']
    assert text.startswith("/** @jsxRuntime classic */\n/** @jsx h */\nimport {createElement as h} from 'preact';")
    assert 'React' not in text


def test_imported_jsx_helper_keeps_its_own_automatic_runtime_directives():
    directives = b'// @jsxRuntime automatic\n// @jsxImportSource preact'
    helper = directives + b"""
import React from 'react';
export function view() { return <tile/>; }
"""
    sources = {
        'test': {'path': '/app/view.test.tsx',
                 'raw': b"import {view} from './helper'; test('view', () => render(view()));"},
        'helper': {'path': '/app/helper.tsx', 'raw': helper},
    }
    program, = repository_test_programs(sources)['programs']
    part, = program['parts']
    text = b'\n'.join(helper[start:end] for start, end in part['ranges'])
    assert text.startswith(directives)
    assert b'<tile/>' in text
    assert b'React' not in text
    assert '@jsx' not in program['text']
