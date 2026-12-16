import re

import pytest

from eviweave.probe import wrap_stage3_atomic_test


@pytest.mark.parametrize("in_imports", [False, True])
def test_typescript_recovery_reports_the_first_bare_escape(in_imports):
    # TypeScript recovers from this malformed function with a file-wide ERROR.
    imports = (
        r"import type { Foo, Bar } from 'foo'\nimport { Baz } from 'baz'"
        if in_imports
        else ""
    )
    body = r"const rows: any[] = []\n\nfunction buildCtx(root: string) {\n return {};\n}\nreturn {rows}"
    result = wrap_stage3_atomic_test(
        {"imports": imports, "body": body}, slot_dest="probe.ts", slot_cmd="vitest"
    )
    assert not result["ok"]
    reason = result["reason"]
    assert "@ts-nocheck" not in reason
    assert "line break" in reason
    assert (imports or body) in reason


def test_javascript_diagnostic_counts_characters_instead_of_utf8_bytes():
    prefix = 'const x = "中文";'
    result = wrap_stage3_atomic_test(
        {"body": prefix + r"\nreturn x"}, slot_dest="probe.js", slot_cmd="jest"
    )
    assert not result["ok"]
    col = re.search(r"syntax_error at \d+:(\d+)", result["reason"])[1]
    assert int(col) == len("    " + prefix) + 1


@pytest.mark.parametrize(
    ("imports", "body"),
    [
        ("", r"x = 1\nreturn x"),
        (r"import math\nimport os", "return math.pi"),
    ],
)
def test_python_malformed_separator_is_rejected_without_unescaping(imports, body):
    result = wrap_stage3_atomic_test(
        {"imports": imports, "body": body}, slot_dest="probe.py", slot_cmd="pytest"
    )
    assert not result["ok"]
    assert "line break" in result["reason"]


@pytest.mark.parametrize(
    ("dest", "body"),
    [
        ("probe.ts", r"return [/\n/.test('a\nb'), `a\nb`]"),
        ("probe.py", r"return 'hello\nworld'"),
    ],
)
def test_valid_newline_escapes_are_preserved(dest, body):
    result = wrap_stage3_atomic_test({"body": body}, slot_dest=dest, slot_cmd="")
    assert result["ok"] and body in result["code"]


def test_string_escapes_do_not_mask_a_distinct_parse_error():
    result = wrap_stage3_atomic_test(
        {"body": r"const x = 'a\nb'; const y = ; return x"},
        slot_dest="probe.ts",
        slot_cmd="",
    )
    assert not result["ok"]
    assert "syntax_error" in result["reason"]
    assert "line break" not in result["reason"]
