"""P0 admits executed tests with native evidence attributable to the selected file."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.v6_host_graft_20261206.p0_regression import (
    has_missing_build_error,
    is_valid_native_test_failure,
    is_valid_native_test_pass,
    resolve_inplace_slot,
)


def _result(output, rc):
    return {"status": "completed", "native_ok": rc == 0, "returncode": rc, "output_tail": output}


def test_pytest_named_failure_quiet_pass_and_all_skipped(tmp_path):
    (tmp_path / "test_math.py").write_text(
        "import pytest\n"
        "def test_add(): assert 1 + 1 == 2\n"
        "def test_subtract(): assert 2 - 1 == 2\n"
        "@pytest.mark.skip\n"
        "def test_skip(): pass\n"
    )

    def execute(node):
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--color=yes", "test_math.py::" + node],
            cwd=tmp_path,
            check=False,
            capture_output=True,
            text=True,
        )
        return _result(proc.stdout, proc.returncode)

    failed = execute("test_subtract")
    assert is_valid_native_test_failure(failed, command="pytest -q /app/test_math.py::test_subtract")
    assert not is_valid_native_test_failure(failed, command="pytest -q test_math.py::test_add")
    assert not is_valid_native_test_failure(failed, command="pytest -q test_other.py")
    assert is_valid_native_test_pass(execute("test_add"), command="pytest -q test_math.py::test_add")
    assert not is_valid_native_test_pass(execute("test_skip"), command="pytest -q test_math.py::test_skip")


def test_vitest_s043_collection_error_is_not_a_failing_case():
    output = (
        "\x1b[31m Failed Suites 1 \x1b[39m\n"
        " FAIL  tests/core/relation.test.ts [ tests/core/relation.test.ts ]\n"
        "Error: Cannot find module '../../dist' imported from '/app/packages/publish/tests/core/relation.test.ts'\n"
        " Test Files  1 failed (1)\n"
        "      Tests  \x1b[2mno tests\x1b[22m\n"
    )
    assert has_missing_build_error(output)
    assert not is_valid_native_test_failure(_result(output, 1), command="vitest run tests/core/relation.test.ts")


def test_vitest_s085_named_shard_failure_and_rebuilt_pass(tmp_path):
    cmd = "npx --no-install vitest run test/sequencers.test.ts"
    output = tmp_path / "output.bin"
    output.write_text(
        " \x1b[31mFAIL\x1b[39m   threads  test/sequencers.test.ts:137:4 > base sequencer > shard x/3\n"
        + "stack trace\n" * 450
        + " Test Files  3 failed (3)\n      Tests  9 failed | 21 passed (30)\n"
    )
    failed = _result(output.read_text()[-4000:], 1)
    assert not is_valid_native_test_failure(failed, command=cmd)
    failed["output"] = str(output)
    assert is_valid_native_test_failure(failed, command=cmd)
    assert not is_valid_native_test_failure(failed, command="vitest run other/sequencers.test.ts")
    rebuilt = _result(
        " ✓  threads  test/sequencers.test.ts (10 tests) 6ms\n Test Files  3 passed (3)\n      Tests  30 passed (30)",
        0,
    )
    assert is_valid_native_test_pass(rebuilt, command=cmd)


@pytest.mark.parametrize(("command", "output", "rc"), [
    ("pytest tests/a.py", "1 failed\nAssertionError", 1),
    ("pytest tests/a.py", "ERROR collecting tests/a.py", 2),
    ("pytest tests/a.py", "PASSED tests/other.py::test_x\n1 passed", 0),
    ("pytest tests/a.py", "0 passed", 0),
    ("jest a.test.ts", "FAIL a.test.ts\nTest suite failed to run\nTests: 0 total", 1),
    ("vitest run a.test.ts", "FAIL a.test.ts [ a.test.ts ]\nTest Files 1 failed\nTests no tests", 1),
    ("vitest run a.test.ts", "Test Files 1 passed\nTests 5 passed", 0),
    ("vitest run a.test.ts", "✓ a.test.ts (4 tests)\nTests 4 skipped", 0),
    ("vitest run a.test.ts", "No test files found", 0),
    ("vitest run a.test.ts", "FAIL a.test.ts > test sort\nTests 1 failed\nTerminated", 143),
    ("mocha a.test.js", "1 failing", 1),
])
def test_missing_or_misaligned_native_evidence_is_ungraded(command, output, rc):
    res = _result(output, rc)
    assert not is_valid_native_test_pass(res, command=command)
    assert not is_valid_native_test_failure(res, command=command)


@pytest.mark.parametrize(("command", "output", "rc"), [
    ("jest --runTestsByPath a.test.ts", "FAIL a.test.ts\n  ● sort › by size\nTests: 1 failed, 1 total", 1),
    ("jest --runTestsByPath a.test.ts", "PASS a.test.ts\nTests: 2 passed, 2 total", 0),
    ("vitest run packages/platform/test/a.test.ts", " ✓ |@effect/platform| test/a.test.ts (19 tests)\nTests 19 passed", 0),
    ("mocha test/a.test.js", "  1 failing\n\n  1) query handles dates:", 1),
    ("mocha test/a.test.js", "  ✔ query handles dates\n\n  1 passing (21ms)", 0),
    ("ava test/a.test.ts", "  ✔ query handles dates\n  ─\n  1 test passed", 0),
])
def test_runner_specific_native_evidence(command, output, rc):
    check = is_valid_native_test_pass if rc == 0 else is_valid_native_test_failure
    assert check(_result(output, rc), command=command)


@pytest.mark.parametrize(("arg", "expected"), [
    ("tests/test_pilot.py::test_pilot", "tests/test_new.py"),
    ("./tests/test_pilot.py::test_pilot", "tests/test_new.py"),
    ("'/app/libs/core/tests/test_pilot.py::test_pilot[x y]'", "/app/libs/next/tests/test_new.py"),
    ('"tests/test_pilot.py"::test_pilot', "tests/test_new.py"),
    ("other/tests/test_pilot.py", None),
    ("--ignore tests/test_pilot.py", None),
    ("tests/test_pilot.py.bak", None),
])
def test_inplace_slot_replaces_the_whole_file_selector(arg, expected):
    slot = {
        "command": f"python -m pytest -q -o addopts='' {arg} --tb=short",
        "workdir": "/app/libs/core",
        "files": [{"destination": "/app/libs/core/tests/test_pilot.py"}],
    }
    result = resolve_inplace_slot("/app/libs/next/tests/test_new.py", slot)
    if expected is None:
        assert result is None
    else:
        assert result["command"] == f"python -m pytest -q -o addopts='' {expected} --tb=short"
        assert result["workdir"] == "/app/libs/next"
