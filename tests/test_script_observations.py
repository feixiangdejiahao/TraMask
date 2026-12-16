"""Use native interpreter output and the same collector as historical replay."""

import shlex
import sys
from hashlib import sha256

from eviweave.behavior_paths import Uses
from eviweave.blobs import BlobStore
from eviweave.execution_evidence import observed_uses
from eviweave.observation_frontier import delegation, frontier, rendered_reads
from eviweave.script_observations import script_observations
from eviweave.trace_guest import execute
from tests.path_fixtures import call_sites


def _record(tmp_path, code, suffix=".py"):
    root = tmp_path / "repo"
    root.mkdir()
    calls = tmp_path / "runtime/calls"
    call = calls / "s1_c0"
    call.mkdir(parents=True)
    argv = [sys.executable, "-u", "-c"] if suffix == ".py" else ["node", "-e"]
    execute(
        {
            "root": str(root),
            "workdir": str(root),
            "env": {},
            "timeout": 10,
            "command": shlex.join([*argv, code]),
            "output": str(call / "output.bin"),
            "trace_directory": str(call / "trace"),
        },
        BlobStore,
    )
    programs = [
        {
            "path": "<inline>" + suffix,
            "kind": "direct_script",
            "text": code,
            "execution_actions": ["s1_c0"],
            "sha256": sha256(code.encode()).hexdigest(),
        }
    ]
    observed = observed_uses(programs, {}, {}, calls=calls)
    records = script_observations(tmp_path / "tests/manifest.json", observed, programs)
    (run,) = records[0]
    return run


def test_printed_state_survives_failure_but_excludes_fork_and_stderr(tmp_path):
    run = _record(
        tmp_path,
        """import os
state = []
for i in range(2):
    state.append(i)
    print("items:", len(state))
    if not os.fork():
        os.write(1, b"items: child\\n")
        os._exit(0)
    os.wait()
    os.write(2, b"items: diagnostic\\n")
raise ValueError("later failure")""",
    )
    assert run["exit"] == 1
    assert run["output_bytes"] == len(b"items: 1\nitems: 2\n")
    assert [
        (o["source_line"], o["expression"], o["output_line"], o["value_text"])
        for o in run["observations"]
    ] == [(5, "len(state)", 1, "1"), (5, "len(state)", 2, "2")]


def test_distinct_console_calls_cannot_claim_the_same_label(tmp_path):
    code = """const r = { ready: true, count: 4 }
if (r.ready) console.log("status", r.ready)
else console.log("status", r.count)
console.log("saved:", r.ready, r.count)
console.log("done")
"""
    run = _record(tmp_path, code, ".js")
    assert run["observations"] == [
        {
            "source_line": 4,
            "arguments": 2,
            "call_range": [
                code.index('console.log("saved:'),
                code.index('\nconsole.log("done")'),
            ],
            "expression": "r.ready, r.count",
            "label": "saved:",
            "value_text": "true 4",
            "output_line": 2,
        }
    ]


def test_no_claim_for_overlapping_prefixes_or_suite_output(tmp_path):
    run = _record(
        tmp_path,
        """if False: print("state", 1)
print("state after", 2)""",
    )
    assert run["exit"] == 0
    assert run["reason"] == "no_unique_label_match"
    assert not run["observations"]
    suite = {0: {"runs": [{"scope": "suite", "exit": 0}]}}
    assert script_observations(tmp_path / "tests/manifest.json", suite, []) == {}


def test_unreached_print_has_no_observed_value(tmp_path):
    run = _record(tmp_path, "if False: print('state', 1)")
    assert run["reason"] == "no_stdout"
    assert not run["observations"]


def _index(code, path="script.py"):
    program = {"label": "U1", "path": path, "kind": "direct_script", "text": code}
    ws = {"uses": [program], "indices": [0], "neighbors": []}
    return Uses(
        ws, [program], call_sites([program]), [], "list dict probe print items", {}
    )


def test_alias_and_continuation_cannot_claim_unreached_label(tmp_path):
    run = _record(
        tmp_path,
        """import builtins
log = builtins.print
if False: print("state", 9)
log("state", 2)
if False: print("other", 8)
print("data", "first\\nother 7")
""",
    )
    assert run["unresolved"][0]["reason"] == "ambiguous_label"
    (o,) = run["observations"]
    assert (o["label"], o["value_text"]) == ("data", "first\nother 7")


def test_same_line_rebinding_preserves_distinct_print_sites(tmp_path):
    code = """a = list()
print('前', a); a = dict(); print('后', a)
"""
    index = _index(code)
    reads = rendered_reads(index, {0: [_record(tmp_path, code)]})
    assert [index.text("U1", r["call_range"]) for r in reads] == [
        "print('前', a)",
        "print('后', a)",
    ]
    assert not any(r["changes_within_run"] for r in reads)


def test_joint_variation_survives_argument_spacing(tmp_path):
    code = """for i in range(2):
    x = list()
    print('actual',x,i)
"""
    index = _index(code)
    rows = frontier(index, rendered_reads(index, {0: [_record(tmp_path, code)]}))
    assert any("joint rendering varies" in s for s in rows)


def test_multiline_node_renderings_keep_their_payload_and_positions(tmp_path):
    code = """for (let i of [1,2]) {
  console.log("items", JSON.stringify([i], null, 2))
}
"""
    index = _index(code, "script.js")
    run = _record(tmp_path, code, ".js")
    assert [o["value_text"] for o in run["observations"]] == ["[\n  1\n]", "[\n  2\n]"]
    (r,) = rendered_reads(index, {0: [run]})
    assert r["changes_within_run"]
    assert r["observations"][run["ref"]] == [1, 4]


def test_delegation_separates_opposite_branches():
    programs = [
        {
            "label": "U1",
            "path": "demo.js",
            "kind": "direct_script",
            "text": "build({items: [1]})",
        },
        {"label": "X1", "path": "demo.js", "kind": "client", "text": "consume([1])"},
    ]
    source = {
        "label": "D1",
        "path": "code.js",
        "kind": "implementation_change",
        "text": "if (ok) consume(a.items); else consume(b.items);",
    }
    ws = {"uses": [*programs, source], "indices": [0], "neighbors": [1]}
    index = Uses(ws, programs, call_sites(programs), [], "items", {})
    first, second = delegation(index)
    assert "is true" in first and "is false" in second


def test_same_line_substring_is_not_a_runtime_observation(tmp_path):
    code = """def probe(x): return x
x=1
print('actual', x); z = probe(x) if x==2 else 2; print(z)
"""
    index = _index(code)
    rows = frontier(index, rendered_reads(index, {0: [_record(tmp_path, code)]}))
    assert any("probe" in row for row in rows)
    assert all("labelled" not in row for row in rows if "probe" in row)
    dead = _index(code.replace("x==2", "False"))
    assert not any("probe" in row for row in frontier(dead, []))


def test_same_action_keeps_interpreters_separate_and_selects_indices(tmp_path):
    calls = tmp_path / "runtime/calls"
    call = calls / "s1_c0"
    call.mkdir(parents=True)
    code = "import sys; print('arg', sys.argv[1])"
    argv = [sys.executable, "-u", "-c", code]
    execute(
        {
            "root": str(tmp_path),
            "workdir": str(tmp_path),
            "env": {},
            "timeout": 10,
            "command": "; ".join(shlex.join([*argv, value]) for value in ["a", "b"]),
            "output": str(call / "output.bin"),
            "trace_directory": str(call / "trace"),
        },
        BlobStore,
    )
    program = {
        "path": "<inline>.py",
        "kind": "direct_script",
        "text": code,
        "execution_actions": ["s1_c0"],
        "sha256": sha256(code.encode()).hexdigest(),
    }
    observed = observed_uses([program], {}, {}, calls=calls)
    manifest = tmp_path / "tests/manifest.json"
    assert script_observations(manifest, observed, [program], indices=[]) == {}
    runs = script_observations(manifest, observed, [program], indices=[0])
    assert [row["observations"][0]["value_text"] for row in runs[0]] == ["a", "b"]
    assert not rendered_reads(_index(code), runs)[0]["changes_within_run"]


def test_same_expression_does_not_collapse_two_independent_output_calls(tmp_path):
    code = """x = list()
print("first", x)
x = list()
print("second", x)
"""
    index = _index(code)
    reads = rendered_reads(index, {0: [_record(tmp_path, code)]})
    rows = frontier(index, reads)
    assert sum("labelled output" in row for row in rows) == 2
    assert len(frontier(index, reads, limit=max(map(len, rows)) + 1)) == 1
