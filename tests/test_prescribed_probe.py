"""A frozen batch program gets the same execution budget as a projected submission."""

import pytest
from test_construct_slot import run_python

from eviweave.agentic_construct import run_agentic_construct
from eviweave.artifacts import read_json, write_json
from eviweave.observation_table import compile_body
from experiments.behavioral_masking.construct_binding_20261214.freeze_interrupted import (
    freeze,
)
from experiments.behavioral_masking.construct_budget_20261212.score import audit_slots


def run_slot(folder, spec, **options):
    def unexpected(*args):
        pytest.fail(
            "frozen submission requested a model turn or repository exploration"
        )

    def execute(candidate, code, directory):
        result = run_python(candidate, code, directory)
        (directory / "probe_run.txt").write_text(code)
        native = directory / "native_delivered"
        write_json(
            native / "plan.json", {"files": [{"destination": "/app/test_probe.py"}]}
        )
        output = native / "output.txt"
        output.write_text(result["output_tail"])
        write_json(
            native / "result.json",
            {
                "status": result["status"],
                "sources": {"before": {}},
                "execution": {
                    "output": str(output),
                    "returncode": result["returncode"],
                },
            },
        )
        return result

    slot = {"assignment_rank": 1, "projected": True, "max_tests": 1}
    return run_agentic_construct(
        case_id="example",
        issue_text="Report the result of rounding.",
        submitted_patch="",
        patch_added_files=set(),
        pairs=[],
        delivered_slot={
            "files": [{"destination": "/app/test_probe.py"}],
            "command": "python -m unittest -q test_probe",
        },
        out_dir=folder,
        read_repo_lines=unexpected,
        search_repo=unexpected,
        symbol_exists_in_base=unexpected,
        file_exists_in_base=unexpected,
        exec_probe=execute,
        chat_turn_fn=unexpected,
        prescribed_probe=spec,
        **(slot | options),
    )


def test_frozen_batch_preserves_slot_audit_and_has_no_author_turns(tmp_path):
    case = tmp_path / "example"
    root = case / "agentic_construct"
    spec = {"test_id": "round", "body": "return {'rows': [round(3.5)]}"}
    programs = [
        spec,
        {**spec, "imports": "from tests.private import value"},
        {**spec, "body": "return {'rows': []}"},
        {**spec, "body": "return {'rows': list(range(0))}"},
        {},
    ]
    write_json(
        root / "selection.json", [{"rank": i} for i, _ in enumerate(programs, 1)]
    )
    probes = []
    for rank, program in enumerate(programs, 1):
        slot = root / "exec" / f"slot_{rank:02d}"
        admitted, context, stats = run_slot(slot, program, assignment_rank=rank)
        assert not (slot / "agent").exists()
        assert context == read_json(slot / "discovered_context.json")
        assert context["turns"] == stats["turns"] == stats["tool_calls"] == 0
        assert stats["tokens_total"] == 0
        assert len(context["probe_attempts"]) == stats["probe_runs"]
        if rank in (2, 3, 5):
            [rejection] = context["submission_errors"]
            assert rejection["turn"] == 0
            reason = {
                2: "PUBLIC_API_GUARD",
                3: "wrap_rejected: empty_rows",
                5: "no program submitted",
            }
            assert reason[rank] in rejection["error"]
            assert stats["submission_errors"] == context["submission_errors"]
        for probe in admitted:
            probe["slot_rank"] = rank
            probe["exec_dir"] = f"{slot.name}/exec/{probe['exec_dir']}"
            probes.append(probe)
    [probe] = probes
    assert probe["candidate_id"] == "example-S3_r01_round"
    assert probe["delivered_graft_ev"]["value"] == {"rows": [4]}
    write_json(case / "frozen.json", {"probes": probes})
    rows = audit_slots(case, allow_fewer=True)
    assert [(r["status"], r["attempts"]) for r in rows] == [
        ("admitted", 1),
        ("no_probe", 0),
        ("no_probe", 0),
        ("rejected", 1),
        ("no_probe", 0),
    ]
    assert rows[3]["align_status"] == "empty_rows"
    assert all(r["responses"] == r["total_tokens"] == 0 for r in rows)


@pytest.mark.parametrize(
    "options",
    [
        {"projected": False},
        {"assignment_rank": None},
        {"max_tests": 2},
        {"binding": "prepare first"},
        {"local_edit": True},
    ],
)
def test_prescribed_requires_one_projected_slot(tmp_path, options):
    with pytest.raises(ValueError, match="ranked"):
        run_slot(tmp_path, {}, **options)


def test_declaring_but_not_calling_an_observer_spends_one_slot_without_admission(
    tmp_path,
):
    body = compile_body("test.py", [1, 2], "def observe(x, stage):\n    return x")
    admitted, context, stats = run_slot(tmp_path, {"test_id": "nested", "body": body})
    assert not admitted and stats["probe_runs"] == 1
    (attempt,) = context["probe_attempts"]
    assert attempt["align_status"] == "missing_return"
    assert attempt["reported_row_phases"] == ["missing_return", "missing_return"]


def test_setup_failures_spend_one_slot_and_keep_their_row_reports(tmp_path):
    body = compile_body(
        "test.py", [1, 2], "reporter = missing_reporter(x)\nreturn reporter"
    )
    admitted, context, stats = run_slot(tmp_path, {"test_id": "prepare", "body": body})
    assert not admitted and stats["probe_runs"] == 1
    assert stats["setup_error_count"] == 1
    (attempt,) = context["probe_attempts"]
    assert attempt["align_status"] == "setup_error"
    assert attempt["reported_row_phases"] == ["setup", "setup"]


def test_explicit_interruption_counts_the_script_without_inventing_a_result(tmp_path):
    run, out = tmp_path / "run", tmp_path / "audit"
    write_json(
        run / "plan/plan.json", {"cases": ["example"], "method": "grounded_suite"}
    )
    case = run / "gen/cases/example"
    root = case / "agentic_construct"
    spec = {"test_id": "round", "imports": "", "body": "return {'rows': [round(3.5)]}"}
    selection = [{"rank": i, "probe": spec} for i in (1, 2)]
    write_json(run / "plan/cases/example/selection.json", selection)
    write_json(root / "selection.json", selection)
    first = root / "exec/slot_01"
    directory = first / "exec/01_example-S3_r01_round"
    write_json(directory / "native_delivered/plan.json", {})
    (directory / "probe_run.txt").write_text("raise AssertionError('never run')")
    admitted, _, _ = run_slot(root / "exec/slot_02", spec, assignment_rank=2)
    freeze(run, out, ["example/1"])
    assert not (first / "discovered_context.json").exists()
    audited = out / "gen/cases/example"
    rows = audit_slots(audited, allow_fewer=True)
    assert [(r["align_status"], r["attempts"]) for r in rows] == [
        ("missing_d0_receipt", 1),
        ("ok", 1),
    ]
    (probe,) = read_json(audited / "frozen.json")["probes"]
    assert (probe["slot_rank"], probe["construct_rank"]) == (2, 1)
    assert probe["delivered_graft_ev"] == admitted[0]["delivered_graft_ev"]
