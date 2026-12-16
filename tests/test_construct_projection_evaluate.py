"""Offline replay checks with generated native probes in local Python processes."""

import json
import subprocess
import sys

import pytest

from eviweave.agentic_construct import run_local_edits
from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.construct_projection_20261212 import evaluate
from research.v6_host_graft_20261206.adjudicate import evidence_rows
from research.v6_host_graft_20261206.exp_runtime import read_slot_result


def _python(slot, side, code, directory, pool):
    assert pool is None
    directory.mkdir(parents=True, exist_ok=True)
    test = directory / "probe_run.txt"
    test.write_text(code + "\ntest_eviweave_oracle_pilot()\n")
    proc = subprocess.run(
        [sys.executable, str(test), slot["checkpoint"]["head"]],
        capture_output=True,
        check=False,
    )
    output = directory / (side + ".bin")
    output.write_bytes(proc.stdout)
    return read_slot_result(
        {
            "execution": {"returncode": proc.returncode, "output": str(output)},
            "status": "completed",
            "sources": {"before": {}},
        }
    )


def _probe(root, folder, body):
    code = wrap_stage3_atomic_test(
        {"imports": "import sys", "body": body},
        slot_dest="/tests/test_probe.py",
        slot_cmd="pytest -s",
    )["code"]
    path = root / "agentic_construct" / "exec" / folder / "probe_run.txt"
    path.parent.mkdir(parents=True)
    path.write_text(code)
    return {
        "case": root.name,
        "candidate_id": "same",
        "exec_dir": folder,
        "graft_arm_code": code,
        "delivered_slot": {"checkpoint": {"head": "D"}},
        "delivered_graft_ev": {"outcome": "returned", "value": {"x": False}},
    }


def test_replay_preserves_order_duplicate_names_and_invalid_reference(
    tmp_path, monkeypatch
):
    run, out = tmp_path / "run", tmp_path / "out"
    root = run / "cases" / "s"
    first = _probe(root, "later", "return {'x': False if sys.argv[1]=='D' else 0}")
    second = _probe(
        root,
        "earlier",
        """if sys.argv[1] == 'R':
    raise ImportError("unknown name")
return {'x': True}""",
    )
    write_json(root / "frozen.json", {"case": "s", "probes": [first, second, first]})
    write_json(run / "cases/empty/frozen.json", {"case": "empty", "probes": []})
    monkeypatch.setattr(evaluate, "load_evaluation_context", lambda: ({}, {}))
    monkeypatch.setattr(
        evaluate,
        "slot_for",
        lambda sid, side, history: {"checkpoint": {"head": side[0].upper()}},
    )
    monkeypatch.setattr(evaluate, "run_in_slot", _python)
    evaluate.evaluate(run, out, ["s", "empty"], 3)
    rows = read_json(out / "graded_rows.json")
    assert rows == read_json(out / "cases/s/observations.json")
    assert [r["candidate_id"] for r in rows] == ["same#01", "same#02", "same#03"]
    assert [r["obs_diff_deliv_vs_ref"] for r in rows] == [True, None, True]
    assert [r["reproduced_delivered"] for r in rows] == [True, False, True]
    assert rows[1]["ref_status"] == "setup_error"
    assert rows[1]["reference_graft_ev"]["outcome"] == "threw"
    assert read_json(out / "summary.json")["empty_cases"] == ["empty"]
    assert "false → 0" in (out / "cases/s/diff.tsv").read_text()
    assert {r["evidence_id"] for r in rows} == {
        r["evidence_id"] for r in evidence_rows(rows, [])
    }
    assert len({r["evidence_id"] for r in rows}) == 3
    with pytest.raises(FileExistsError):
        evaluate.evaluate(run, out, ["s"], 3)


def test_replay_requires_exact_frozen_script_and_snapshot(tmp_path):
    root = tmp_path / "s"
    probe = _probe(root, "p", "return {'x': False}")
    with pytest.raises(ValueError, match="snapshot"):
        evaluate.replay_one(
            root,
            tmp_path / "out",
            {"delivered": {"checkpoint": {"head": "other"}}},
            1,
            probe,
        )
    probe["graft_arm_code"] += "\n"
    with pytest.raises(ValueError, match="probe differs"):
        evaluate.replay_one(root, tmp_path / "out", {}, 1, probe)


def test_replay_difference_distinguishes_missing_and_null():
    assert list(evaluate.differences({"a": [3], "b": None}, {"a": [1, 2]})) == [
        '$["a"].length 1 → 2',
        '$["a"][0] 3 → 1',
        '$["b"] null → <absent>',
    ]


def test_isolated_edits_reuse_setup_keep_contexts_and_executions_separate(tmp_path):
    root = tmp_path / "sample"
    slot = {
        "files": [{"destination": "/app/test_slot.py"}],
        "command": "pytest -s test_slot.py",
        "checkpoint": {"head": "delivered"},
    }
    pairs = [
        {"rank": n, "A": {"text": f"f({n})"}, "B": {"text": "g()"}} for n in (1, 3, 7)
    ]
    inputs = []

    def emit(messages, tools, directory, tag):
        inputs.append(messages[1]["content"])
        spec = {
            "test_id": "compare",
            "imports": "import sys",
            "body": "return {'version': sys.argv[1]}",
        }
        call = {"name": "run_probe_test", "arguments": json.dumps(spec)}
        calls = [{"id": "one", "type": "function", "function": call}]
        return {"choices": [{"message": {"tool_calls": calls}}]}

    def run(cid, code, path):
        # _python invokes the native test by appending a call in a separate file.
        write_json(path / "invocation.json", {"candidate": cid})
        (path / "probe_run.txt").write_text(code)
        return _python(slot, "delivered", code, path / "process", None)

    probes, stats = run_local_edits(
        pairs=pairs,
        previous=[{"stage3_imports": "import sys", "host_code": "other_test()"}],
        max_tests=2,
        case_id=root.name,
        issue_text="Check g(f(x)).",
        submitted_patch="",
        patch_added_files=set(),
        delivered_slot=slot,
        out_dir=root / "agentic_construct",
        read_repo_lines=None,
        search_repo=None,
        symbol_exists_in_base=None,
        file_exists_in_base=None,
        chat_turn_fn=emit,
        exec_probe=run,
    )
    assert "f(1)" in inputs[0] and "f(3)" not in inputs[0]
    assert "f(1)" not in inputs[1] and "f(3)" in inputs[1]
    assert all("import sys" in s and "other_test()" not in s for s in inputs)
    assert [p["pair_rank"] for p in probes] == [1, 3]
    assert [p["construct_rank"] for p in probes] == [1, 2]
    assert len({p["candidate_id"] for p in probes}) == stats["turns"] == 2
    for p in probes:
        folder = root / "agentic_construct" / "exec" / p["exec_dir"]
        assert (folder / "probe_run.txt").read_text() == p["graft_arm_code"]
        assert p["delivered_graft_ev"]["value"] == {"version": "delivered"}
