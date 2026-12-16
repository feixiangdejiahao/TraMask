"""A ranked assignment gets one submission, including rejected attempts."""

import json
import subprocess
import sys

import pytest

from eviweave.agentic_construct import run_agentic_construct
from eviweave.probe import parse_graft_observations


def tool(name, call_id, **arguments):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }


def run_python(_cid, code, directory):
    directory.mkdir(parents=True)
    (directory / "test_probe.py").write_text(code)
    result = subprocess.run(
        [sys.executable, "-m", "unittest", "-q", "test_probe"],
        cwd=directory,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=10,
        check=False,
    )
    return {
        "status": "completed",
        "returncode": result.returncode,
        "arms": parse_graft_observations(result.stdout),
        "output_tail": result.stdout,
    }


def construct(
    out_dir, turns, *, max_tests=1, local_edit=False, binding=None, projected=False
):
    replies = iter(turns)

    def chat(_messages, _tools, _agent_dir, _turn):
        if projected:
            assert [t["function"]["name"] for t in _tools] == ["run_probe_test"]
        return {"choices": [{"message": {"tool_calls": next(replies)}}]}

    def unexpected_read(*args):
        pytest.fail(f"Unexpected repository access {args}")

    return run_agentic_construct(
        case_id="sample",
        issue_text="Report the result of rounding a float.",
        submitted_patch="",
        patch_added_files=set(),
        pairs=[],
        delivered_slot={
            "files": [{"destination": "/app/test_probe.py"}],
            "command": "python -m unittest -q test_probe",
        },
        out_dir=out_dir,
        read_repo_lines=unexpected_read,
        search_repo=unexpected_read,
        symbol_exists_in_base=unexpected_read,
        file_exists_in_base=unexpected_read,
        exec_probe=run_python,
        chat_turn_fn=chat,
        assignment_rank=7,
        binding=binding,
        max_tests=max_tests,
        max_turns=2 if projected else 5,
        projected=projected,
        local_edit=local_edit,
    )


def test_first_submission_wins_before_parallel_dispatch(tmp_path):
    read = tool("read_patch_diff", "read", path="core.py")
    batch = [
        tool("read_file", "extra", path="core.py"),
        tool("run_probe_test", "z", test_id="round", body="return round(2.5)"),
        tool("run_probe_test", "a", test_id="different", body="return round(3.5)"),
    ]
    admitted, context, stats = construct(tmp_path, [[read], batch])
    assert stats["turns"] == 2
    assert stats["probe_runs"] == 1
    assert context["admitted_ids"] == ["sample-S3_r07_round"]
    assert admitted[0]["delivered_graft_ev"]["value"] == 2
    assert len(list((tmp_path / "exec").iterdir())) == 1


@pytest.mark.parametrize(
    ("imports", "body", "alignment"),
    [
        ("", "return round(missing_value)", "setup_error"),
        (
            "from math import missing_value",
            "return round(missing_value)",
            "no_observation",
        ),
    ],
)
def test_native_failure_spends_slot_even_with_a_valid_correction(
    tmp_path, imports, body, alignment
):
    first = tool("run_probe_test", "first", test_id="round", imports=imports, body=body)
    correction = tool(
        "run_probe_test", "fix", test_id="round", body="return round(3.5)"
    )
    admitted, context, stats = construct(tmp_path, [[first, correction], [correction]])
    assert not admitted
    assert stats["turns"] == stats["probe_runs"] == 1
    (attempt,) = context["probe_attempts"]
    assert attempt["align_status"] == alignment
    if alignment == "no_observation":
        assert attempt["returncode"] != 0


@pytest.mark.parametrize(
    ("imports", "body"),
    [
        ("from tests.test_round import sample", "return sample"),
        ("", "assert round(2.5) == 2"),
    ],
)
def test_rejection_before_execution_cannot_select_a_second_proposal(
    tmp_path, imports, body
):
    first = tool("run_probe_test", "first", test_id="bad", imports=imports, body=body)
    second = tool("run_probe_test", "second", test_id="valid", body="return round(2.5)")
    admitted, context, stats = construct(tmp_path, [[first, second], [second]])
    assert not admitted and not context["probe_attempts"]
    assert stats["turns"] == 1 and stats["probe_runs"] == 0
    assert not (tmp_path / "exec").exists()


@pytest.mark.parametrize(
    "options", [{"max_tests": 0}, {"max_tests": 2}, {"local_edit": True}]
)
def test_ranked_assignment_cannot_share_its_budget(tmp_path, options):
    with pytest.raises(ValueError, match="one execution per ranked contrast"):
        construct(tmp_path, [], **options)


def test_preparation_never_executes_the_draft(tmp_path):
    draft = tool("prepare_probe", "draft", test_id="round", body="return round(2.5)")
    final = tool("run_probe_test", "final", test_id="round", body="return round(3.5)")
    admitted, context, stats = construct(
        tmp_path, [[draft], [final]], binding="use a second half-integer"
    )
    assert stats["probe_runs"] == len(context["probe_attempts"]) == 1
    assert admitted[0]["delivered_graft_ev"]["value"] == 4


def test_no_dispatch_with_missing_preparation(tmp_path):
    final = tool("run_probe_test", "early", test_id="round", body="return round(3.5)")
    admitted, _, stats = construct(tmp_path, [[final]], binding="use a control")
    assert not admitted and stats["probe_runs"] == 0
    assert stats["protocol_error"] == "execution requested before static preparation"


def test_projected_use_executes_directly_and_never_reacts_to_native_failure(tmp_path):
    for name, body in [("ok", "return round(2.5)"), ("fail", "return undefined_name")]:
        proposal = tool("run_probe_test", name, test_id=name, body=body)
        admitted, _, stats = construct(tmp_path / name, [[proposal]], projected=True)
        assert stats["probe_runs"] == stats["turns"] == 1
        assert bool(admitted) == (name == "ok")


def test_empty_submission_spends_one_slot_without_an_executable_draft(tmp_path):
    empty = tool("run_probe_test", "empty")
    admitted, _, stats = construct(tmp_path, [[empty]], projected=True)
    assert not admitted and stats["probe_runs"] == 0
    assert stats["turns"] == 1
    assert "no program submitted" in stats["submission_errors"][0]["error"]


def test_static_rejection_allows_one_revision_before_execution(tmp_path):
    draft = tool(
        "run_probe_test",
        "draft",
        test_id="round",
        imports="from tests.private import value",
        body="return round(value)",
    )
    final = tool("run_probe_test", "final", test_id="round", body="return round(2.5)")
    admitted, _, stats = construct(tmp_path, [[draft], [final]], projected=True)
    assert stats["guard_rejects"] == stats["probe_runs"] == 1
    assert stats["turns"] == 2 and admitted[0]["delivered_graft_ev"]["value"] == 2
    assert len(list((tmp_path / "exec").iterdir())) == 1


def test_projected_use_has_no_read_loop(tmp_path):
    read = tool("read_file", "extra", path="core.py")
    _, _, stats = construct(tmp_path, [[read]], projected=True)
    assert stats["turns"] == 1 and stats["probe_runs"] == 0
    assert stats["protocol_error"] == "expected a single test submission"


def test_return_inside_helper_only_gets_one_static_correction(tmp_path):
    body = "items = []\ndef probe():\n    return {'sum': sum(items)}"
    unused = tool("run_probe_test", "bad", test_id="sum", body=body)
    final = tool("run_probe_test", "ok", test_id="sum", body=body+"\nreturn probe()")
    probes, ctx, stats = construct(tmp_path, [[unused], [final]], projected=True)
    assert stats["probe_runs"] == 1 and probes[0]["delivered_graft_ev"]["value"] == {"sum": 0}
    assert ctx["submission_errors"] == stats["submission_errors"]
    assert "missing_outer_return" in stats["submission_errors"][0]["error"]


@pytest.mark.parametrize(("imports", "body", "reason"), [
    (r"import json\nimport math", "return {'rows': [1]}", "syntax_error"),
    ("", "break\nreturn {'rows': [1]}", "syntax_error"),
    ("", "return {'rows': []}", "empty_rows"),
])
def test_invalid_program_can_be_corrected_before_the_one_native_run(tmp_path, imports, body, reason):
    draft = tool("run_probe_test", "draft", test_id="round", imports=imports, body=body)
    final = tool("run_probe_test", "final", test_id="round", body="return {'rows': [round(2.5)]}")
    probes, ctx, stats = construct(tmp_path, [[draft], [final]], projected=True)
    assert reason in ctx["submission_errors"][0]["error"]
    assert stats["turns"] == 2 and stats["probe_runs"] == 1
    assert probes[0]["delivered_graft_ev"]["value"] == {"rows": [2]}


def test_dynamically_empty_table_spends_slot_and_keeps_diagnostic(tmp_path):
    draft = tool("run_probe_test", "first", test_id="sum", body="return {'rows': list(range(0))}")
    probes, ctx, stats = construct(tmp_path, [[draft]], projected=True)
    assert stats["turns"] == stats["probe_runs"] == 1
    assert not probes and ctx["probe_attempts"][0]["align_status"] == "empty_rows"


def test_static_rejection_without_submission_retains_final_reason(tmp_path):
    bad = tool("run_probe_test", "bad", test_id="sum", body="def x(): return 2")
    probes, ctx, stats = construct(tmp_path, [[bad], [bad]], projected=True)
    assert stats["probe_runs"] == 0 and not probes
    assert [e["turn"] for e in ctx["submission_errors"]] == [1, 2]
    _, ctx, stats = construct(tmp_path / "no_tool", [[]], projected=True)
    assert stats["probe_runs"] == 0
    assert stats["protocol_error"] == ctx["protocol_error"] == "turn 1: no tool call"


def test_setup_only_table_keeps_diagnostics_without_admitting_a_probe(tmp_path):
    proposal = tool("run_probe_test", "row", test_id="row", body="""
        try:
            prepare()
        except NameError as exc:
            return {'rows': [{'input': 1, 'phase': 'setup', 'error': str(exc)}]}
    """)
    probes, ctx, stats = construct(tmp_path, [[proposal]], projected=True)
    assert not probes and stats["admitted_count"] == 0
    (attempt,) = ctx["probe_attempts"]
    assert attempt["align_status"] == "setup_error"
    assert attempt["reported_row_phases"] == ["setup"]
    assert "prepare" in attempt["delivered_graft_ev"]["value"]["rows"][0]["error"]
