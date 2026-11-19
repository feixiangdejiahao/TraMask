import json

import pytest

from eviweave.blobs import BlobStore
from eviweave.callback_setup_replay import runner_setup_outcomes

PATH = "/work/tests/stream.js"
SUITE = ("Public stream", "buffered")
NAME = "emits once"
FAIL = """  Public stream
    buffered
      1) "before each" hook for "emits once"

  0 passing (4ms)
  1 failing

  1) Public stream
       buffered
         "before each" hook for "emits once":
     TypeError: unavailable
      at Context.<anonymous> (tests/stream.js:17:3)
"""
PASS = """  Public stream
    buffered
      ✔ emits once

  1 passing (5ms)
"""


def replay(root, reports):
    # Real trace records contain the process's execution ID and blob-backed
    # write chunks. Two runner invocations may share an action output file.
    executions, chunks = {}, {}
    for ref, report in reports.items():
        action, number = ref.split(":")
        trace = root / "runtime/calls" / action / "trace"
        if action not in chunks:
            trace.mkdir(parents=True)
            BlobStore(trace / "blobs").create()
            chunks[action] = []
        store = BlobStore(trace / "blobs")
        command = ["node", "/work/node_modules/.bin/mocha", "tests/stream.js"]
        execution = int(number)
        while len(chunks[action]) < execution:
            chunks[action].append({"kind": "read", "execution": 0, "pid": 99})
        chunks[action].append(
            {
                "kind": "exec",
                "pid": execution + 100,
                "execution": execution,
                "argv": command,
            }
        )
        chunks[action].append(
            {
                "kind": "read",
                "pid": execution + 100,
                "execution": execution,
                "version": {"path": PATH, "sha256": "version-a"},
                "binding": "matches_read_bytes",
            }
        )
        raw = report.encode()
        for data in (raw[:11], raw[11:]):
            chunks[action].append(
                {
                    "kind": "stream_write",
                    "descriptor": 1,
                    "execution": execution,
                    "pid": execution + 100,
                    "bytes": len(data),
                    "data": store.put(data),
                }
            )
        chunks[action].append(
            {
                "kind": "exit",
                "execution": execution,
                "pid": execution + 100,
                "returncode": 1 if " failing" in report else 0,
            }
        )
        executions[ref] = {
            "action": action,
            "argv": command,
            "cwd": "/work",
            "input_bindings": [
                {"path": PATH, "sha256": "version-a", "read_events": ["read"]}
            ],
        }
    for action, events in chunks.items():
        path = root / "runtime/calls" / action / "trace/events.jsonl"
        path.write_text(
            "".join(json.dumps(dict(row, id=i)) + "\n" for i, row in enumerate(events))
        )
        (path.parent.parent / "result.json").write_text(
            json.dumps(
                {
                    "trace": "trace",
                    "status": "completed",
                    "timed_out": False,
                    "trace_events": len(events),
                }
            )
        )
    return executions


def program(refs):
    return {
        "path": PATH,
        "sha256": "version-a",
        "execution_refs": refs,
        "execution_actions": sorted({ref.split(":")[0] for ref in refs}),
    }


@pytest.mark.parametrize(
    "text",
    [
        FAIL.replace("buffered", "direct"),
        FAIL.replace("emits once", "emits twice"),
        FAIL.replace("before each", "after each"),
        FAIL.replace("tests/stream.js", "examples/stream.js"),
        FAIL.replace(":17:", ":18:"),
        FAIL.split("      at")[0] + FAIL.replace("buffered", "direct"),
        FAIL + FAIL.replace("1)", "2)").replace("tests/stream.js", "other/stream.js"),
        PASS + FAIL,
        "  1 failing\n",
        PASS.split("  1 passing")[0],
        FAIL.split("\n  1) Public stream")[1],
        FAIL.replace("1 failing", "2 failing"),
        PASS.replace("1 passing", "2 passing"),
        PASS.replace("      ✔", "      - emits once\n      ✔").replace(
            "1 passing (5ms)", "1 passing (5ms)\n  1 pending"
        ),
    ],
)
def test_wrong_suite_test_hook_or_frame_cannot_exclude_a_version(tmp_path, text):
    executions = replay(tmp_path, {"a:11": text})
    outcome = runner_setup_outcomes(executions, tmp_path)
    assert outcome(program(["a:11"]), SUITE, NAME, [[16, 17]]) is None


def test_each_runner_uses_only_its_own_stdout_and_exact_file_version(tmp_path):
    executions = replay(tmp_path, {"a:11": FAIL, "a:24": PASS, "b:7": "  5 passing\n"})
    outcome = runner_setup_outcomes(executions, tmp_path)

    def check(refs):
        return outcome(program(refs), SUITE, NAME, [[17, 17]])

    assert check(["a:11"]) == "setup_failed"
    assert check(["a:11", "a:24", "b:7"]) == "observed"
    assert check(["a:11", "b:7"]) is None
    assert (
        outcome(
            {**program(["a:11"]), "execution_actions": ["a", "c"]},
            SUITE,
            NAME,
            [[17, 17]],
        )
        is None
    )
    executions["a:24"]["argv"].append("tests/other.js")
    assert check(["a:11", "a:24"]) is None
    executions["a:11"]["input_bindings"].append(
        {"path": PATH, "sha256": "version-b", "read_events": ["read"]}
    )
    assert check(["a:11"]) is None


@pytest.mark.parametrize(
    "damage",
    [
        "timeout",
        "unresolved_stdout",
        "child_stdout",
        "missing_exit",
        "missing_blob",
        "partial_trace",
    ],
)
def test_incomplete_runner_evidence_is_unknown(tmp_path, damage):
    executions = replay(tmp_path, {"a:11": FAIL})
    trace = tmp_path / "runtime/calls/a/trace/events.jsonl"
    result = trace.parent.parent / "result.json"
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    if damage == "timeout":
        result.write_text(
            json.dumps({**json.loads(result.read_bytes()), "timed_out": True})
        )
    elif damage == "unresolved_stdout":
        rows[-2]["kind"] = "unresolved_io"
    elif damage == "child_stdout":
        rows[-2]["pid"] += 1
    elif damage == "missing_exit":
        rows[-1]["pid"] += 1
    elif damage == "missing_blob":
        (trace.parent / "blobs" / rows[-2]["data"]).unlink()
    else:
        rows.pop()
    trace.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert (
        runner_setup_outcomes(executions, tmp_path)(
            program(["a:11"]), SUITE, NAME, [[17, 17]]
        )
        is None
    )


def test_a_passing_name_may_belong_to_an_indirectly_loaded_test(tmp_path):
    executions = replay(tmp_path, {"a:11": PASS})
    trace = tmp_path / "runtime/calls/a/trace/events.jsonl"
    rows = [json.loads(line) for line in trace.read_text().splitlines()]
    store = BlobStore(trace.parent / "blobs")
    source = b"describe('Public stream', () => describe('buffered', () => it('emits once', () => {})));"
    rows[0] = {
        **rows[-4],
        "version": {"path": "/work/helpers/extra.js", "sha256": store.put(source)},
    }
    rows.insert(-3, rows.pop(0))
    trace.write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert (
        runner_setup_outcomes(executions, tmp_path)(
            program(["a:11"]), SUITE, NAME, [[17, 17]]
        )
        is None
    )
