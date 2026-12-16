"""Only authored validation bodies can leave the historical source archive."""

import hashlib
import json

from eviweave.blobs import BlobStore
from eviweave.check_history import check_history, validation_processes
from experiments.behavioral_masking.construct_budget_20261212.index_checks import clean


def history(rows, *, budget=26000):
    programs, sources = [], {}
    for n, (kind, path, steps, text) in enumerate(rows):
        prefix = "# 不属于本测试\n"
        refs = [f"s{step}_c0" for step in steps]
        sources[n] = {"text": prefix + text + "\nother_code()", "execution_refs": refs}
        programs.append(
            {
                "source": n,
                "sha256": str(n),
                "path": path,
                "name": "test_a",
                "body_range": [len(prefix.encode()), len((prefix + text).encode())],
                "kind": kind,
                "execution_actions": [] if path == "read.py" else refs,
            }
        )
    processes = {
        p["source"]: [{"ref": r, "status": "runner"} for r in p["execution_actions"]]
        for p in programs
    }
    return check_history(
        programs, sources, {"tests.py": "0"}, processes, clean=clean, budget=budget
    )


def test_numeric_chronology_retains_reverted_literal_and_order():
    text = history(
        [
            ("formal_test", "tests.py", [12, 2], "x = apply('before')\nassert x == 3"),
            ("formal_test", "tests.py", [10], "x = apply('after')\nassert x == 2"),
        ]
    )
    assert text.index("edit 2 -> 10") < text.index("edit 10 -> 12")
    assert "-x = apply('before')\n-assert x == 3" in text
    assert "+x = apply('after')\n+assert x == 2" in text
    assert "submitted version" in text
    assert "不属于" not in text and "other_code" not in text


def test_one_off_checks_are_not_falsely_linked_and_file_reads_are_marked():
    text = history(
        [
            (
                "direct_script",
                "/tmp/demo.py",
                [4],
                "open_stream()\nprint(close_stream())",
            ),
            ("direct_script", "<inline>.py", [5], "print(one())"),
            ("direct_script", "<inline>.py", [6], "print(two())"),
            ("formal_test", "read.py", [7], "assert three()"),
            ("formal_test", "unseen.py", [], "assert missing()"),
            ("validation_input", "data.py", [8], "print(unverified())"),
        ]
    )
    assert "absent from submitted inventory" in text
    assert "open_stream()\nprint(close_stream())" in text
    assert text.index("print(one())") < text.index("print(two())")
    assert "edit" not in text and "file read only" in text
    assert "missing" not in text and "unverified" not in text


def test_disclosure_precedes_diff_and_omits_editors():
    text = history(
        [
            (
                "formal_test",
                "tests.py",
                [8],
                "assert send('name@example.org')\nassert ok(3)",
            ),
            (
                "formal_test",
                "tests.py",
                [10],
                "assert os.environ['PRIVATE']\nassert ok(4)",
            ),
            ("direct_script", "<inline>.py", [9], "print(open('secret.txt').read())"),
        ]
    )
    assert "name@example.org" not in text and "PRIVATE" not in text
    assert "secret.txt" not in text
    assert "-assert ok(3)" in text and "+assert ok(4)" in text


def test_excerpt_preserves_observation_boundaries_within_budget():
    body = "begin()\n" + "work()\n" * 900 + "assert finished()"
    text = history([("formal_test", "tests.py", [4], body)], budget=600)
    assert len(text) <= 600
    assert "begin()" in text and "…" in text and "assert finished()" in text


def test_only_the_version_executed_after_an_edit_supplies_setup(tmp_path):
    path = "/app/check.py"
    programs, sources, executions = [], {}, {}
    for n, code, refs in [
        (0, "from lib import old\nprint(old())", ["s2_c0:1", "s3_c0:1"]),
        (1, "from lib import new\nprint(new())", ["s3_c0:2"]),
    ]:
        sha = hashlib.sha256(code.encode()).hexdigest()
        sources[n] = {"text": code, "execution_refs": refs}
        programs.append(
            {
                "path": path,
                "kind": "direct_script",
                "name": "<program>",
                "source": n,
                "sha256": sha,
                "body_range": [0, len(code)],
                "execution_refs": refs,
                "execution_actions": [r.split(":")[0] for r in refs],
            }
        )
        for ref in refs:
            argv = (
                ["sed", "-i", "s/old/new/g", path]
                if ref == "s3_c0:1"
                else ["python", "check.py"]
            )
            executions[ref] = {
                "action": ref.split(":")[0],
                "argv": argv,
                "cwd": "/app",
                "input_bindings": [{"source": n, "path": path, "sha256": sha}],
            }
    for action, codes in [("s2_c0", [1]), ("s3_c0", [0, 0])]:
        trace = tmp_path / action / "trace"
        trace.mkdir(parents=True)
        with (trace / "events.jsonl").open("w") as f:
            for i, code in enumerate(codes, 1):
                print(json.dumps({"kind": "exec", "execution": i, "pid": i}), file=f)
                print(
                    json.dumps(
                        {"kind": "exit", "execution": i, "pid": i, "returncode": code}
                    ),
                    file=f,
                )
                print(
                    json.dumps(
                        {"kind": "exit", "execution": i, "pid": i + 30, "returncode": 1}
                    ),
                    file=f,
                )
    runs = validation_processes(programs, executions, tmp_path)
    assert runs[0][-1] == {"ref": "s3_c0:1", "status": "file read only"}
    text = check_history(
        programs, sources, {path: programs[1]["sha256"]}, runs, clean=clean
    )
    assert "[step 2, earlier version, runner exit 1]" in text
    assert "[step 3, earlier version" not in text
    assert "[step 3, edit 2 -> 3, submitted version, runner]" in text
    assert "[step 3, submitted version, runner]\nfrom lib import new" in text

    # A successful run at the same path cannot establish the wrong version.
    executions["s3_c0:2"]["input_bindings"][0]["sha256"] = programs[0]["sha256"]
    mismatched = validation_processes(programs, executions, tmp_path)
    assert mismatched[1] == [{"ref": "s3_c0", "status": "entry unconfirmed"}]


def test_inline_source_is_bound_to_the_process_reading_its_bytes(tmp_path):
    trace = tmp_path / "s4_c0/trace"
    trace.mkdir(parents=True)
    blobs = BlobStore(trace / "blobs")
    blobs.create()
    rows = [
        {"kind": "exec", "execution": 2, "pid": 10, "argv": ["python", "-"]},
        {
            "kind": "stream_read",
            "execution": 2,
            "descriptor": 0,
            "data": blobs.put(b"print("),
        },
        {
            "kind": "stream_read",
            "execution": 2,
            "descriptor": 0,
            "data": blobs.put(b"42)"),
        },
        {"kind": "exit", "execution": 2, "pid": 10, "returncode": 0},
        {
            "kind": "exec",
            "execution": 3,
            "pid": 30,
            "argv": ["python", "-c", "print(43)"],
        },
    ]
    (trace / "events.jsonl").write_text("\n".join(map(json.dumps, rows)))
    programs = [
        {
            "source": n,
            "path": "<inline>.py",
            "kind": "direct_script",
            "execution_actions": ["s4_c0"],
            "sha256": hashlib.sha256(f"print({n})".encode()).hexdigest(),
        }
        for n in (42, 43, 44)
    ]
    runs = validation_processes(programs, {}, tmp_path)
    assert runs[42] == [{"ref": "s4_c0:2", "status": "runner"}]
    assert runs[43][0]["status"] == "exit unobserved"
    assert runs[44][0]["status"] == "entry unconfirmed"
