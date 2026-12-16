from eviweave.anchors import _parser
from eviweave.validation_programs import recover_validation_programs


def recovery(raw, body):
    start = raw.index(body)
    result = recover_validation_programs([{
        'id': 'chosen', 'source': 'historical', 'name': 'chosen',
        'start': start, 'end': start + len(body), 'kind': 'formal_test',
        'execution_actions': ['s1_c0']}], {
        'historical': {'path': '/app/example.test.ts', 'raw': raw}})
    program = result['programs'][0]
    assert b'\n'.join(raw[a:b] for a, b in program['ranges']).decode() == program['text']
    assert not _parser('.ts').parse(program['text'].encode()).root_node.has_error
    return result


def recover(raw, body):
    return recovery(raw, body)['programs'][0]


def test_parameterized_suite_keeps_table_binding_and_mock_without_sibling_tests():
    body = b'test("chosen", () => expect(read()).toEqual(process.env.CI))'
    raw = (b'import {describe, test, beforeAll, expect, vi} from "vitest";\n'
           b'import {read} from "./reader";\n'
           b'vi.mock("node:fs");\n'
           b'const modes = ["true", "false"];\n'
           b'describe.each(modes)("CI %s", (isCI) => {\n'
           b'beforeAll(() => { process.env.CI = isCI; });\n' + body + b';\n'
           b'test("unrelated", () => forbidden());\n});')
    program = recover(raw, body)
    assert 'describe.each(modes)("CI %s", (isCI) => {' in program['text']
    assert 'const modes = ["true", "false"]' in program['text']
    assert 'process.env.CI = isCI' in program['text']
    assert 'vi.mock("node:fs")' in program['text']
    assert 'unrelated' not in program['text'] and 'forbidden' not in program['text']


def test_nested_suite_frames_remain_parseable_and_keep_each_parameter():
    body = b'it("chosen", () => verify(left, right))'
    raw = (b'describe.each([1, 2])("outer", (left) => {\n'
           b'describe.each(["x", "y"])("inner", (right) => {\n' + body + b';\n'
           b'it("other inner", () => unrelated());\n});\n'
           b'it("other outer", () => unrelated());\n});')
    program = recover(raw, body)
    assert 'describe.each([1, 2])' in program['text']
    assert 'describe.each(["x", "y"])' in program['text']
    assert 'unrelated' not in program['text']


def test_expression_suite_callback_keeps_original_registration_frame():
    body = b'it("chosen", () => verify(mode))'
    raw = b'describe.each([1])("suite", (mode) => ' + body + b');'
    assert 'describe.each([1])' in recover(raw, body)['text']


def test_mock_import_alias_and_namespace_keep_source_dependencies():
    body = b'test("chosen", () => verify())'
    for imported, call in [
            (b'import {vi as mocking} from "vitest";', b'mocking.mock(target)'),
            (b'import * as framework from "vitest";', b'framework.vi.mock(target)'),
            (b'import {jest as mocking} from "@jest/globals";', b'mocking.doMock(target)')]:
        raw = imported + b'\nconst target = "node:fs";\n' + call + b';\n' + body
        text = recover(raw, body)['text']
        assert call.decode() in text and 'const target' in text


def test_mock_from_unrelated_object_or_shadowed_binding_is_not_setup():
    body = b'test("chosen", () => verify())'
    for setup in [
            b'import {vi} from "another-library"; vi.mock("unrelated");',
            b'const vi = {mock: (x) => x}; vi.mock("unrelated");',
            b'const jest = {mock: (x) => x}; jest.mock("unrelated");',
            b'import {something as vi} from "vitest"; vi.mock("unrelated");',
            b'import {vi} from "vitest"; function unused(vi) { vi.mock("unrelated"); }']:
        text = recover(setup + b'\n' + body, body)['text']
        assert 'unrelated' not in text


def test_setup_in_other_suite_is_not_added_to_selected_test():
    body = b'test("chosen", () => verify())'
    raw = (b'import {vi} from "vitest";\n'
           b'describe("other", () => { vi.mock("unrelated"); test("other", () => bad()); });\n'
           b'describe("selected", () => { vi.mock("node:fs"); ' + body + b'; });')
    text = recover(raw, body)['text']
    assert 'vi.mock("node:fs")' in text
    assert 'unrelated' not in text and 'bad()' not in text


def test_concise_sibling_callback_mock_does_not_become_module_setup():
    body = b'test("chosen", () => verify())'
    raw = (b'import {vi} from "vitest";\n'
           b'test("other", () => vi.mock("unrelated"));\n' + body)
    assert 'unrelated' not in recover(raw, body)['text']


def test_mock_setup_keeps_original_condition_and_full_call_chain():
    body = b'test("chosen", () => verify())'
    for setup in [b'if (enabled) vi.doMock("node:fs");',
                  b'enabled && vi.doMock("node:fs");',
                  b'jest.mock("node:fs").unmock("node:fs");']:
        raw = b'import {vi} from "vitest";\nconst enabled = false;\n' + setup + b'\n' + body
        assert setup.decode() in recover(raw, body)['text']


def test_conditional_group_with_sibling_tests_is_not_copied_as_setup():
    body = b'test("chosen", () => verify())'
    raw = (b'import {vi} from "vitest";\n'
           b'if (enabled) { vi.mock("unrelated"); test("other", () => bad()); }\n' + body)
    assert 'unrelated' not in recover(raw, body)['text']


def test_parameterized_registration_retains_if_or_short_circuit_condition():
    body = b'it("chosen", () => verify(mode))'
    suite = b'describe.each([1])("suite", (mode) => { ' + body + b'; });'
    for registration in [b'if (enabled) ' + suite,
                         b'if (enabled) { ' + suite + b' it("unrelated", () => bad()); }',
                         b'enabled && (' + suite[:-1] + b');']:
        raw = b'const enabled = false;\n' + registration
        text = recover(raw, body)['text']
        assert 'const enabled = false' in text
        assert ('if (enabled)' in text) or ('enabled &&' in text)
        assert 'unrelated' not in text and 'bad()' not in text


def test_parameterized_registration_in_else_keeps_guard_without_other_test():
    body = b'it("chosen", () => verify(mode))'
    suite = b'describe.each([1])("suite", (mode) => { ' + body + b'; });'
    for original in [b'if (enabled) { it("other", () => bad()); } else { ' + suite + b' }',
                     b'if (enabled) it("other", () => bad()); else ' + suite]:
        text = recover(b'const enabled = false;\n' + original, body)['text']
        assert 'if (enabled)' in text and 'else' in text
        assert 'bad()' not in text and 'other' not in text


def test_parameterized_registration_keeps_loop_binding_without_sibling():
    body = b'it("chosen", () => verify(group, mode))'
    raw = (b'for (const group of ["a", "b"]) { describe.each([1])("suite", (mode) => { '
           + body + b'; it("sibling", () => bad()); }); }')
    text = recover(raw, body)['text']
    assert 'for (const group of ["a", "b"])' in text
    assert 'sibling' not in text and 'bad()' not in text


def test_semicolonless_else_keeps_original_control_as_unresolved_context():
    body = b'it("chosen", () => verify(mode))'
    suite = b'describe.each([1])("suite", (mode) => { ' + body + b'; });'
    context = b'if (enabled) it("other", () => bad())\nelse ' + suite
    raw = b'const enabled = false;\n' + context
    result = recovery(raw, body)
    program, = result['programs']
    issue, = result['unresolved']
    assert 'other' not in program['text'] and 'bad()' not in program['text']
    assert 'if (enabled)' not in program['text'] and 'else' not in program['text']
    assert 'describe.each([1])("suite", (mode) => {' in program['text']
    assert issue['reason'] == 'suite_registration_control_context_not_recovered'
    assert issue['details'] == ['else_consequence_has_no_source_empty_statement']
    assert raw[slice(*issue['context']['range'])] == context
    assert raw[slice(*issue['registration']['range'])] == suite[:-1]
    assert 'text' not in issue['context'] and 'text' not in issue['registration']
    assert program['unresolved_contexts'][0]['context'] == issue['context']
    assert program['source'] == 'historical' and program['body_range'] == [raw.index(body), raw.index(body) + len(body)]


def test_short_circuit_sibling_keeps_original_control_as_unresolved_context():
    body = b'it("chosen", () => verify(mode))'
    suite = b'describe.each([1])("suite", (mode) => { ' + body + b'; })'
    context = b'enabled && (' + suite + b', it("other", () => bad()))'
    result = recovery(b'const enabled = false;\n' + context + b';', body)
    program, = result['programs']
    issue, = result['unresolved']
    assert 'other' not in program['text'] and 'bad()' not in program['text']
    assert 'enabled &&' not in program['text']
    assert (b'const enabled = false;\n' + context + b';')[slice(*issue['context']['range'])] == context
    assert issue['details'] == ['short_circuit_expression_contains_other_registration']


def test_unrecovered_nested_guard_does_not_leave_partial_control_scaffold():
    body = b'it("chosen", () => verify(mode))'
    suite = b'describe.each([1])("suite", (mode) => { ' + body + b'; });'
    context = b'if (outer) { if (inner) it("other", () => bad())\nelse ' + suite + b' }'
    result = recovery(b'const outer = true, inner = false;\n' + context, body)
    program, = result['programs']
    issue, = result['unresolved']
    assert 'other' not in program['text'] and 'bad()' not in program['text']
    assert 'if (' not in program['text'] and 'else' not in program['text']
    assert (b'const outer = true, inner = false;\n' + context)[slice(*issue['context']['range'])] == context
