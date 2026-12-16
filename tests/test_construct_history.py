"""Behavioral evidence passed to Construct, independent of benchmark fixtures."""

from eviweave.usage_projection import project_uses
from eviweave.verification_history import decisions, ordered_choices, validation_edits
from experiments.behavioral_masking.construct_budget_20261212.index_choices import index


def test_history_exposes_source_once_without_importing_old_verdict():
    use = {
        "path": "scratch.py",
        "name": "demo",
        "text": "stream.consume()",
        "kind": "direct_script",
        "execution_refs": ["s3_c0:9", "s3_c0:10", "s7_c0:4"],
    }
    other = {
        "path": "lib.py",
        "name": "consume",
        "text": "def consume(self): ...",
        "kind": "source_declaration",
    }
    pairs = [
        {
            "rank": 2,
            "A": use,
            "B": other,
            "code_connections": [{"relation": "link", "target": "consume"}],
            "plan": {"instruction": "abstain"},
        },
        {"rank": 9, "A": other, "B": use},
    ]
    text = project_uses(
        pairs, {"s3_c0": "before", "s7_c0": "after", "s4_c0": "unrelated"}
    )
    assert "[P2 | A=U1" in text and "[P9 | A=U2" in text
    assert text.count("stream.consume()") == 1
    assert "@s3_c0 before" in text and "@s7_c0 after" in text
    assert "link consume" in text and "unrelated" not in text and "abstain" not in text


def test_chronological_change_keeps_displaced_check():
    def version(step, text):
        return {
            "path": "tests/test_sample.py",
            "text": text,
            "execution_refs": [f"s{step}_c0:1"],
        }

    edit = validation_edits(
        [
            version(11, "x = call()\nassert x is not None"),
            version(2, "x = call()\nassert x == 2"),
        ]
    )
    assert "steps 2 -> 11" in edit
    assert "-assert x == N" in edit and "+assert x is not None" in edit


def test_alternative_in_original_discussion_retains_step():
    text = decisions(
        [
            (2, "Some ordinary progress."),
            (10, "The calculate_order result is ambiguous, I assume it is stable."),
        ],
        {"calculate_order", "stable"},
    )
    assert "step 10 " in text and "stable" in text
    assert "step 2 " not in text
    assert "ambiguous" not in text


def test_alternative_projects_repeated_symbols_and_relations_in_source_order():
    rows = ordered_choices(
        [(7, "Use enqueue(local_only) rather than flush(enqueue(local_only))")],
        "Calls to enqueue are buffered.",
        "def flush(): ...",
    )
    assert rows == "choice 7 | enqueue,[VS],flush,enqueue"


def test_evidence_is_diverse_and_grounded_in_the_issue():
    steps = [
        (4, "Does publish wait until drain?"),
        (5, "Does publish wait until drain?"),
        (6, "Will reset run before release?"),
        (7, "The helper runs after cleanup."),
        (8, "I assume publish needs drain."),
    ]
    out = ordered_choices(steps, "publish and reset", "drain release helper cleanup")
    assert out.splitlines() == [
        "reconsider 8 | publish,drain",
        "order 4 | publish,[UNTIL],drain",
        "order 6 | reset,[BEFORE],release",
    ]
    capped = ordered_choices(steps, "publish and reset", "drain release", per_cue=1)
    assert len(capped.splitlines()) == 2


def test_local_index_excludes_commands_observations_and_identifying_lines():
    public = {
        "issue": "append or replace",
        "submitted_patch": "record notify dump fetch\napi_key=internal_name",
    }
    trajectory = {
        "steps": [
            {"source": "user", "step_id": 1, "message": "append before record"},
            {
                "source": "agent",
                "step_id": 2,
                "reasoning_content": (
                    "replace rather than append internal_name\n"
                    "user.email=record@example.org\n"
                    "password=notify"
                ),
                "tool_calls": [{"arguments": {"command": "dump before append"}}],
                "observation": {"output": "replace after fetch"},
            },
        ]
    }
    assert index(trajectory, public) == "choice 2 | replace,[VS],append"
