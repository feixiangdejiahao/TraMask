"""Scope and provenance of historical validation observations."""

import hashlib
import json

from eviweave.blobs import BlobStore
from eviweave.execution_evidence import observed_uses


def test_runner_exit_never_becomes_a_named_verdict(tmp_path):
    trace = tmp_path / "s9_c0/trace"
    trace.mkdir(parents=True)
    path = "/app/tests/test_cache.py"
    digest = hashlib.sha256(b"def test_read(): pass\n").hexdigest()
    binding = {"source": "current", "path": path, "sha256": digest}
    programs = [
        dict(binding, kind="repository_test", name="test_read"),
        dict(binding, kind="registration_unknown", name="possible"),
        dict(binding, kind="formal_test", sha256="changed"),
        dict(binding, kind="formal_test", path="/app/other.py"),
        dict(binding, kind="formal_test", source="other"),
    ]
    executions = {
        "s9_c0:8": {
            "action": "s9_c0",
            "argv": ["python", "-m", "pytest", "-q"],
            "cwd": "/app",
            "input_bindings": [binding],
        }
    }
    write = {"kind": "stream_write", "execution": 8, "descriptor": 1, "pid": 20}
    events = [
        {"kind": "exec", "execution": 8, "pid": 20},
        dict(write, pid=22, id=12, bytes=9),
        dict(write, descriptor=2, id=14, bytes=8),
        dict(write, id=15, bytes=20),
        dict(write, id=19, bytes=30),
        {"kind": "exit", "execution": 8, "pid": 20, "returncode": 1},
        {"kind": "exit", "execution": 8, "pid": 22, "returncode": 0},
    ]
    (trace / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    observed = observed_uses(programs, executions, {path: digest}, calls=tmp_path)
    assert observed.keys() == {0, 1}
    assert (
        observed[0]
        == observed[1]
        == {
            "version": "submitted",
            "runs": [
                {
                    "scope": "suite",
                    "ref": "s9_c0:8",
                    "exit": 1,
                    "stdout": {"first": 15, "last": 19, "bytes": 50},
                }
            ],
        }
    )


def test_imported_files_and_editor_reads_are_not_script_entries(tmp_path):
    trace = tmp_path / "s4_c0/trace"
    trace.mkdir(parents=True)
    main = {"source": "main", "path": "/app/start.py", "sha256": "old"}
    imported = {"source": "helper", "path": "/app/helper.py", "sha256": "lib"}
    programs = [dict(b, kind="direct_script") for b in [main, imported]]
    executions = {
        f"s4_c0:{i}": {
            "action": "s4_c0",
            "argv": argv,
            "cwd": "/app",
            "input_bindings": [main, imported],
        }
        for i, argv in enumerate([["sed", "start.py"], ["python", "start.py"]])
    }
    events = [
        {"kind": "exec", "execution": 0, "pid": 10},
        {"kind": "exit", "execution": 0, "pid": 10, "returncode": 0},
        {"kind": "exec", "execution": 1, "pid": 11},
    ]
    (trace / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    observed = observed_uses(
        programs, executions, {main["path"]: "new"}, calls=tmp_path
    )
    assert observed == {
        0: {
            "version": "earlier",
            "runs": [
                {"ref": "s4_c0:1", "scope": "script", "exit": None, "stdout": None}
            ],
        }
    }


def test_inline_entry_requires_matching_interpreter_bytes(tmp_path):
    trace = tmp_path / "s2_c0/trace"
    trace.mkdir(parents=True)
    blobs = BlobStore(trace / "blobs")
    blobs.create()
    events = [
        {"kind": "exec", "execution": 2, "pid": 7, "argv": ["python", "-"]},
        {
            "kind": "stream_read",
            "execution": 2,
            "pid": 7,
            "descriptor": 0,
            "data": blobs.put(b"print("),
        },
        {
            "kind": "stream_read",
            "execution": 2,
            "pid": 7,
            "descriptor": 0,
            "data": blobs.put(b"2)"),
        },
        {"kind": "exit", "execution": 2, "pid": 7, "returncode": 0},
    ]
    (trace / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    programs = [
        {
            "path": "<inline>.py",
            "kind": "direct_script",
            "execution_actions": ["s2_c0"],
            "sha256": hashlib.sha256(src).hexdigest(),
        }
        for src in [b"print(1)", b"print(2)"]
    ]
    observed = observed_uses(programs, {}, {}, calls=tmp_path)
    assert observed == {
        1: {
            "version": "inline",
            "runs": [{"ref": "s2_c0:2", "scope": "script", "exit": 0, "stdout": None}],
        }
    }


def test_check_flag_before_entry_only_parses_the_program(tmp_path):
    trace = tmp_path / "s6_c0/trace"
    trace.mkdir(parents=True)
    source = {"source": "unit", "path": "/app/probe.js", "sha256": "first"}
    entries = [
        ["node", "-c", "probe.js"],
        ["node", "--check", "probe.js"],
        ["node", "probe.js", "--check"],
    ]
    executions = {}
    events = []
    for i, argv in enumerate(entries):
        executions[f"s6_c0:{i}"] = {
            "action": "s6_c0",
            "argv": argv,
            "cwd": "/app",
            "input_bindings": [source],
        }
        events.append({"kind": "exec", "execution": i, "pid": i + 1, "argv": argv})
        events.append({"kind": "exit", "execution": i, "pid": i + 1, "returncode": 0})
    (trace / "events.jsonl").write_text("\n".join(map(json.dumps, events)))
    observed = observed_uses(
        [dict(source, kind="direct_script")], executions, {}, calls=tmp_path
    )
    assert observed[0]["version"] == "temporary"
    assert [r["ref"] for r in observed[0]["runs"]] == ["s6_c0:2"]
