"""Exercise table probes using the native slot wrapper and observation reader."""

import shutil
import subprocess

import pytest
from test_construct_slot import run_python

from eviweave.observation_table import compile_body
from eviweave.probe import (
    parse_graft_observations,
    reported_row_phases,
    wrap_stage3_atomic_test,
)


def execute(tmp_path, destination, inputs, body):
    python = destination.endswith(".py")
    result = wrap_stage3_atomic_test(
        {"body": compile_body(destination, inputs, body)},
        slot_dest=destination,
        slot_cmd="python -m unittest" if python else "node",
        check_submission=True,
    )
    assert result["ok"], result
    if python:
        arms = run_python("sample", result["code"], tmp_path / "runner")["arms"]
    else:
        node = shutil.which("node")
        if not node:
            pytest.skip("node unavailable")
        proc = subprocess.run(
            [node, "-e", result["code"]],
            check=True,
            text=True,
            capture_output=True,
            timeout=10,
        )
        arms = parse_graft_observations(proc.stdout)
    (event,) = arms["graft"]["events"]
    assert event["outcome"] == "returned"
    return event


def test_python_snapshots_inputs_and_handles_failures_per_row(tmp_path):
    inputs = [{"items": [1]}, {"items": []}, {}, {"items": [2]}]
    body = '''message = """a
  b"""
items = x["items"]
stage("operation")
if not items:
    raise ValueError(message)
items.append(3)
stage("read")
return items'''
    event = execute(tmp_path, "/app/test_probe.py", inputs, body)
    assert reported_row_phases(event) == ["observed", "operation", "setup", "observed"]
    assert event["value"]["rows"] == [
        {"input": inputs[0], "phase": "observed", "value": [1, 3]},
        {"input": inputs[1], "phase": "operation", "error": "ValueError: a\n  b"},
        {"input": {}, "phase": "setup", "error": "KeyError: 'items'"},
        {"input": inputs[3], "phase": "observed", "value": [2, 3]},
    ]


def test_javascript_awaits_each_row_and_records_undefined(tmp_path):
    inputs = [{"items": ["a"]}, {"items": []}, None, {"items": ["b"]}]
    body = """if (x === null) throw new TypeError("null input");
stage("operation");
await Promise.resolve();
const first = x.items.shift();
stage("read");
if (first === "a") throw new RangeError("missing");
return first;"""
    event = execute(tmp_path, "/app/test.js", inputs, body)
    assert reported_row_phases(event) == ["read", "observed", "setup", "observed"]
    assert event["value"]["rows"] == [
        {"input": inputs[0], "phase": "read", "error": "RangeError: missing"},
        {"input": inputs[1], "phase": "observed", "value": {"__ew_undefined": True}},
        {"input": None, "phase": "setup", "error": "TypeError: null input"},
        {"input": inputs[3], "phase": "observed", "value": "b"},
    ]


def test_python_keeps_a_synchronous_outer_function_for_asyncio_run(tmp_path):
    body = """import asyncio
async def read():
    await asyncio.sleep(0)
    return x
return asyncio.run(read())"""
    event = execute(tmp_path, "/app/test_probe.py", [False, None], body)
    assert event["value"]["rows"] == [
        {"input": False, "phase": "observed", "value": False},
        {"input": None, "phase": "observed", "value": None},
    ]


@pytest.mark.parametrize(
    ("destination", "body"),
    [
        ("test.py", "if x:\n    return None"),
        ("test.py", "# comment\n    if x:\n        return None"),
        ("test.js", "if (x) return null;"),
    ],
)
def test_fallthrough_is_not_a_null_observation(tmp_path, destination, body):
    event = execute(tmp_path, destination, [False, True], body)
    assert reported_row_phases(event) == ["missing_return", "observed"]
    assert event["value"]["rows"] == [
        {"input": False, "phase": "missing_return"},
        {"input": True, "phase": "observed", "value": None},
    ]


def test_typescript_observer_passes_projected_slot_check():
    body = "const value: number = await Promise.resolve(x); return value;"
    result = wrap_stage3_atomic_test(
        {"body": compile_body("probe.test.ts", [1], body)},
        slot_dest="probe.test.ts",
        slot_cmd="vitest run probe.test.ts",
        check_submission=True,
    )
    assert result["ok"], result


@pytest.mark.parametrize("destination", ["test.py", "test.ts"])
def test_bad_source_is_rejected_by_the_normal_slot_check(destination):
    result = wrap_stage3_atomic_test(
        {"body": compile_body(destination, [1], r"stage('read')\nreturn x")},
        slot_dest=destination,
        slot_cmd="",
        check_submission=True,
    )
    assert not result["ok"] and "syntax_error" in result["reason"]


@pytest.mark.parametrize(
    ("destination", "body"),
    [
        (
            "/app/test_probe.py",
            "a = globals().setdefault('same_list', [])\na.append(x)\nreturn a",
        ),
        (
            "/app/test.js",
            "globalThis.sameList ??= []; globalThis.sameList.push(x); return globalThis.sameList;",
        ),
    ],
)
def test_later_actions_do_not_modify_a_previous_observation(
    tmp_path, destination, body
):
    event = execute(tmp_path, destination, [1, 2], body)
    assert [r["value"] for r in event["value"]["rows"]] == [[1], [1, 2]]
