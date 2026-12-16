from test_context_material import example
from test_grounded import materials

from eviweave.context_material import _reuse_locations
from eviweave.experiment_input import pair_context
from eviweave.grounded import design_input, experiments


def test_transfer_keeps_three_separate_sources_and_their_actual_roles():
    e = dict(materials(), cross="grounded_reuse", changes={})
    row = {
        "variant": "Use altered",
        "keep": "Apply the setup",
        "control": "Original",
        "read": "Read the same object",
        "sources": {
            "keep": ["P2.B", "C1"],
            "variant": ["P1.B"],
            "control": ["P1.A"],
            "read": ["P1.A"],
        },
    }
    (item,) = experiments({"selected": [row]}, e)
    assert set(item["pair_ranks"]) == {1, 2}
    assert set(item["sides"]) == {"P1.A", "P1.B", "P2.B"}
    assert "P1.A for control, read" in [b["use"] for b in item["basis"]]
    _, body, history, _ = pair_context(item, "", e)
    assert "read(altered)" in body and "read(original)" in body
    assert "run()" in body and "show(value)" not in body
    assert "edit 12" in history
    assert item["change"].startswith("Control Original")


def test_invalid_reuse_citation_cannot_shift_the_slot_or_open_another_fragment():
    e = dict(materials(), cross="grounded_reuse")
    sources = {"keep": ["P2.A"], "variant": ["P2.B"], "control": [], "read": []}
    good = {
        "keep": "P1",
        "variant": "C2",
        "control": "plain",
        "read": "value",
        "sources": sources,
    }
    tests = [
        dict(good, sources=dict(sources, keep=[ref]))
        for ref in ("P3.A", "P2.D", "C2", "P1")
    ]
    fixed, *bad, last = experiments({"selected": [*tests, good]}, e)
    assert all("invalid" in item for item in bad)
    assert last["rank"] == 6 and last["sides"] == ["P2.A", "P2.B"]
    assert "read(altered)" in pair_context(fixed, "", e)[1]
    instruction, _ = design_input(
        {"issue": "example", "submitted_patch": "", "patch_added_files": set()}, e
    )
    assert "exactly 9" in instruction


def test_shared_call_with_omitted_argument_is_located_in_utf8_source():
    records, archive, _ = example()
    pair = dict(records[0][1], rank=3)
    sites = {s: archive["programs"][pair[s]["id"]]["sites"] for s in "AB"}
    lines = list(_reuse_locations(pair, {"common": ["target"]}, sites, "target"))
    assert lines[1:] == [
        "P3.A L2 target() may feed print(v.label)",
        "P3.B L1 target({'count': 5}) may feed print(q.size)",
    ]
    assert "arg0" in lines[0]
    assert not list(_reuse_locations(pair, {"common": []}, sites, "target"))


def test_domain_labels_do_not_import_or_reject_evidence():
    e = dict(materials(), cross="grounded_reuse", changes={})
    row = {
        "keep": "Supply column C1 and coordinate P1.A",
        "variant": "compare P42 and C999",
        "control": "P2",
        "read": "C2",
        "sources": {"keep": [], "variant": ["P2.B"], "control": [], "read": []},
    }
    (item,) = experiments({"selected": [row]}, e)
    assert item["sides"] == ["P2.B"] and not item["checks"]
    assert item["contrast"] == row["keep"]
    assert pair_context(item, "", e)[2] == ""


def test_new_module_can_inform_plans_without_becoming_a_public_entry():
    from eviweave.probe import extract_patch_added_files

    patch = "diff --git a/pkg/new.py b/pkg/new.py\n--- /dev/null\n+++ b/pkg/new.py\n@@ -0,0 +1 @@\n+def open_it(): pass"
    task = {
        "issue": "Expose open_it",
        "submitted_patch": patch,
        "patch_added_files": extract_patch_added_files(patch),
    }
    e = dict(materials(), cross="grounded_reuse")
    instruction, text = design_input(task, e)
    assert '"sources"' in instruction
    assert "/app/pkg/new.py" in text and "Do not import" in text
    _, text = design_input(dict(task, issue="Expose pkg.new"), e)
    assert "IMPLEMENTATION EVIDENCE ONLY" not in text


def test_reuse_planner_receives_selected_uses_and_consumers_without_the_full_diff():
    e = dict(materials(), cross="grounded_reuse", changes={})
    e["relations"]["1"] = "P1.A L1 read(original) may feed show(value)"
    task = {
        "issue": "Read both values",
        "submitted_patch": (
            "diff --git a/src/data.py b/src/data.py\n"
            "--- a/src/data.py\n+++ b/src/data.py\n@@ -1 +1 @@\n"
            "-hidden = 0\n+unrelated_detail = 3\n"
        ),
        "patch_added_files": set(),
    }
    _, message = design_input(task, e)
    assert e["relations"]["1"] in message
    assert "read(altered)" in message and e["check_blocks"][0] in message
    assert "unrelated_detail" not in message
    _, full = design_input(task, dict(e, cross="grounded_minimal"))
    assert "unrelated_detail" in full


def call_hints(a, b, common, issue=""):
    from eviweave.operation_contexts import operation_sites
    from eviweave.program_search import program_profile

    pair = {"rank": 1}
    sites = {}
    for s, code in zip("AB", (a, b), strict=True):
        part = {
            "id": s,
            "path": "client.py",
            "text": code,
            "name": "client",
            "kind": "direct_script",
            "parts": [],
        }
        pair[s] = part
        sites[s] = operation_sites(program_profile(part))["sites"]
    return list(_reuse_locations(pair, {"common": common}, sites, issue))


def test_call_differences_preserve_string_data_and_ignore_layout():
    assert not call_hints("target({'key': 1})", "target({ 'key' : 1 })", ["target"])
    hints = call_hints("target('a  b')", "target('a b')", ["target"])
    assert "target('a  b')" in hints[1] and "target('a b')" in hints[2]


def test_identical_input_sets_are_not_a_new_argument_contrast():
    assert not call_hints("f(1)\nf(2)", "f(2)\nf(1)", ["f"])
    hints = call_hints("f(1)\nf(2)\nf(3)", "f(2)\nf(1)", ["f"])
    assert "f(3)" in hints[1]


def test_same_relevance_prefers_an_operation_feeding_an_observation():
    a, b = "assertion(subject(1))", "assertion(subject(2))"
    assert "subject" in call_hints(a, b, ["assertion", "subject"])[0]
    assert (
        "assertion" in call_hints(a, b, ["assertion", "subject"], "Change assertion")[0]
    )


def test_unrelated_candidate_does_not_become_a_wrapper():
    a = "action(1)\nrecord(subject(2))"
    b = "action(2)\nrecord(subject(3))"
    assert "at action " in call_hints(a, b, ["action", "subject", "record"])[0]


def test_writer_sees_module_limit_before_submission_and_rejection_names_it(tmp_path):

    from test_construct_slot import run_python, tool

    from eviweave.agentic_construct import run_agentic_construct
    from eviweave.probe import patch_added_import_paths

    def submit(messages, tools, folder, turn):
        assert "/app/pkg/impl.py" in messages[1]["content"]
        if turn == "turn_01":
            imports = "import pkg.impl as helper"
        else:
            feedback = messages[-1]["content"].splitlines()[0]
            assert "pkg.impl" in feedback and "under an alias" in feedback
            imports = "import math"
        call = tool(
            "run_probe_test",
            turn,
            test_id="sample",
            imports=imports,
            body="return math.floor(3.5)",
        )
        return {"choices": [{"message": {"tool_calls": [call]}}]}

    def unexpected(*args):
        raise AssertionError(args)

    admitted, _, stats = run_agentic_construct(
        case_id="sample",
        issue_text="Check rounding",
        submitted_patch="",
        patch_added_files=patch_added_import_paths(["pkg/impl.py"]),
        pairs=[],
        delivered_slot={
            "files": [{"destination": "/app/test_probe.py"}],
            "command": "python -m unittest -q test_probe",
        },
        out_dir=tmp_path,
        read_repo_lines=unexpected,
        search_repo=unexpected,
        symbol_exists_in_base=unexpected,
        file_exists_in_base=unexpected,
        exec_probe=run_python,
        chat_turn_fn=submit,
        assignment_rank=1,
        max_tests=1,
        max_turns=2,
        projected=True,
        experiment_prompt="Use a public call.",
    )
    assert stats["probe_runs"] == 1
    assert admitted[0]["delivered_graft_ev"]["value"] == 3
