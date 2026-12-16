"""Tests for `eviweave.review` (slim 3-principle Review Gate + base_commit tools)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from eviweave import llm
from eviweave.agent_tools import parse_json_reply
from eviweave.review import (
    build_slim_review_user_prompt,
    normalize_review_decision,
    parse_review_response,
    run_slim_review,
)


def _mixed_review():
    return {
        "test_defect_explains_output": False,
        "test_audit_note": "Valid CLI invocation.",
        "contract_audits": [
            {"index": 0, "verdict": "withhold", "compliant_witness": "row shape unspecified"},
            {"index": 1, "verdict": "confirm", "compliant_witness": ""},
        ],
        "decision": "confirm_alarm",
        "confirmed_index": 1,
        "reason": "Exit code violates the spec.",
    }


def test_review_reports_all_confirmed_indices_and_preserves_selected_primary():
    reply = _mixed_review()
    reply["contract_audits"].append({"index": 2, "verdict": "confirm", "compliant_witness": ""})
    reply["confirmed_index"] = 2
    normalized = normalize_review_decision(reply, 3)
    assert normalized["decision"] == "confirm_alarm"
    assert normalized["confirmed_indices"] == [1, 2]
    assert normalized["confirmed_index"] == 2


def test_withhold_is_distinct_from_invalid_review():
    reply = _mixed_review()
    reply["contract_audits"].pop()
    reply.update(decision="withhold", confirmed_index=-1, test_defect_explains_output=True)
    assert normalize_review_decision(reply, 1)["decision"] == "withhold"
    del reply["test_defect_explains_output"]
    assert normalize_review_decision(reply, 1)["decision"] == "protocol_error"


@pytest.mark.parametrize("change", [
    {"test_defect_explains_output": True},
    {"test_defect_explains_output": "false"},
    {"test_defect_explains_output": None},
    {"confirmed_index": 0},
    {"confirmed_index": True},
    {"confirmed_index": "1"},
    {"confirmed_index": 2},
    {"decision": "withhold", "confirmed_index": -1},
    {"test_audit_note": ""},
    {"reason": " "},
    {"contract_audits": [_mixed_review()["contract_audits"][1]]},
    {"contract_audits": [_mixed_review()["contract_audits"][1]] * 2},
])
def test_invalid_submission_cannot_promote_a_confirmed_fragment(change):
    result = normalize_review_decision({**_mixed_review(), **change}, 2)
    assert result["decision"] == "protocol_error" and result["reason"]
    assert result["confirmed_index"] == -1 and result["confirmed_indices"] == []
    assert result["contract_audits"] == []


@pytest.mark.parametrize("change", [
    {"index": False}, {"index": "0"}, {"index": -1}, {"index": 3},
    {"verdict": "maybe"}, {"compliant_witness": ""},
])
def test_invalid_withheld_audit_blocks_confirmation(change):
    reply = _mixed_review()
    reply["contract_audits"][0].update(change)
    assert normalize_review_decision(reply, 2)["decision"] == "protocol_error"


def test_complete_evidence_reaches_review():
    prompt = build_slim_review_user_prompt(
        issue_text="x" * 5100 + "issue end",
        base_safe_files=[],
        test_path="/app/test.py",
        test_code="#" * 6100 + "test end",
        delivered_ev={"value": "x" * 3600 + "delivery end"},
        base_ev={"value": "x" * 2600 + "base end"},
        base_equals_new=False,
        failing_contracts=[{
            "contract": {"value": "x" * 410 + "contract end", "issue_quote": "x" * 210 + "quote end"},
            "check": {"reason": "wrong value"},
        }, {"contract": {"op": "has_path"}, "check": {}}, {"contract": {"op": "equals", "value": None}, "check": {}}],
    )
    for field in ("issue", "test", "delivery", "base", "contract", "quote"):
        assert field + " end" in prompt
    assert "op=has_path path=[] expected=<omitted>" in prompt
    assert "op=equals path=[] expected=null" in prompt


def test_run_slim_review_constant_tools_and_base_anchor(tmp_path: Path):
    calls = {"n": 0}
    tools_constant: list[bool] = []

    def _chat(messages, tools, out_dir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
        calls["n"] += 1
        tools_constant.append(bool(tools) and not json_object)
        if calls["n"] == 1:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "r1",
                            "type": "function",
                            "function": {"name": "read_base_file", "arguments": json.dumps({"path": "src/cli.py", "start_line": 1, "end_line": 40})},
                        }],
                    }
                }],
                "usage": {"prompt_tokens": 200, "completion_tokens": 20, "total_tokens": 220, "prompt_tokens_details": {"cached_tokens": 100}},
            }
        return {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "sub1",
                        "type": "function",
                        "function": {
                            "name": "submit_review_decision",
                            "arguments": json.dumps({
                                "test_defect_explains_output": False,
                                "test_audit_note": "Valid CLI invocation; exit code 0 contradicts spec.",
                                "contract_audits": [
                                    {"index": 0, "verdict": "confirm", "compliant_witness": ""},
                                    {"index": 1, "verdict": "withhold", "compliant_witness": "extra row from setup"},
                                ],
                                "decision": "confirm_alarm",
                                "confirmed_index": 0,
                                "reason": "Violating bulk UPDATE exited 0 instead of non-zero.",
                            }),
                        },
                    }],
                }
            }],
            "usage": {"prompt_tokens": 300, "completion_tokens": 40, "total_tokens": 340, "prompt_tokens_details": {"cached_tokens": 200}},
        }

    failing = [
        {"contract": {"op": "not_equals", "path": ["exit_code"], "value": 0, "issue_quote": "exits 0 only if committed"}, "check": {"reason": "op=not_equals"}},
        {"contract": {"op": "equals", "path": ["rows"], "value": [1], "issue_quote": "rolls back"}, "check": {"reason": "op=equals"}},
    ]
    res = run_slim_review(
        issue_text="bulk --safe-mode exits 0 only if committed, otherwise rolls back and exits non-zero.",
        base_safe_files=["src/cli.py"],
        test_path="/app/tests/test_cli.py",
        test_code="return {'exit_code': 0, 'rows': [1, 2]}",
        delivered_ev={"outcome": "returned", "value": {"exit_code": 0, "rows": [1, 2]}},
        failing_contracts=failing,
        out_dir=tmp_path / "rev",
        read_base_lines=lambda p, s, e: f"FILE {p}",
        search_base_repo=lambda pat, pfx: "(0 matches)",
        chat_turn_fn=_chat,
        base_ev={"outcome": "returned", "value": {"exit_code": 2, "rows": [1]}},
        base_equals_new=False,
        max_turns=4,
    )
    assert tools_constant == [True, True]
    assert res["decision"] == "confirm_alarm"
    assert res["confirmed_index"] == 0
    assert res["base_anchor_used"] is True
    assert (tmp_path / "rev" / "review_result.json").is_file()


@pytest.mark.parametrize("text", [
    '{"decision": "confirm_alarm", "reason"',
    '{"reason": "partial',
    '{"reason": ',
    '{"decision": "withhold", "decision": "confirm_alarm"}',
    '{"value": NaN}',
    'Commentary {"x": 1}',
    '[]',
])
def test_no_repair_or_guessing_of_terminal_json(text):
    with pytest.raises(ValueError):
        parse_json_reply(text)


def test_json_mode_preserves_response_and_usage_without_synthesizing_a_verdict(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("xmcp_base_url=https://example.test\nxmcp_api_key=test\n")
    raw = {
        "choices": [{"message": {"content": '{"decision": "confirm_alarm", "reason"'}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 23, "completion_tokens": 11, "total_tokens": 34},
    }
    out = tmp_path / "recorded"
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=raw))) as client:
        monkeypatch.setattr(llm, "_HTTP_CLIENT", client)
        with pytest.raises(ValueError):
            llm.complete("judge", "review", out, root=tmp_path)
    assert json.loads((out / "response.json").read_text()) == raw
    assert json.loads((out / "usage.json").read_text())["usage"] == raw["usage"]
    assert not (out / "parsed.json").exists()


def test_archived_review_rejects_multiple_or_mixed_submissions():
    submit = {"function": {"name": "submit_review_decision", "arguments": json.dumps(_mixed_review())}}
    lookup = {"function": {"name": "read_base_file", "arguments": '{"path": "file.py"}'}}
    for calls in ([submit, submit], [lookup, submit]):
        raw = {"choices": [{"message": {"tool_calls": calls}, "finish_reason": "tool_calls"}]}
        assert parse_review_response(raw, 2)["decision"] == "protocol_error"


@pytest.mark.parametrize("message, finish", [
    ({"content": "", "reasoning_content": "still thinking"}, "stop"),
    ({"content": json.dumps(_mixed_review())}, "length"),
    ({"tool_calls": [{"function": {
        "name": "submit_review_decision",
        "arguments": json.dumps(_mixed_review()).split('"reason":')[0] + '"reason"',
    }}]}, "tool_calls"),
])
def test_malformed_review_ends_without_retry_and_keeps_costs(tmp_path: Path, message, finish):
    def chat(messages, tools, out_dir, turn_tag, json_object):
        assert turn_tag == "turn_01"
        return {
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 25, "total_tokens": 145},
        }

    result = run_slim_review(
        issue_text="The CLI should return nonzero.",
        base_safe_files=[],
        test_path="/app/test.py",
        test_code="return {'exit_code': 0}",
        delivered_ev={"outcome": "returned", "value": {"exit_code": 0}},
        failing_contracts=[
            {"contract": {"op": "equals", "path": ["rows"], "value": []}, "check": {"reason": "wrong shape"}},
            {"contract": {"op": "not_equals", "path": ["exit_code"], "value": 0}, "check": {"reason": "exit"}},
        ],
        out_dir=tmp_path,
        read_base_lines=lambda p, s, e: "",
        search_base_repo=lambda pat, pfx: "",
        chat_turn_fn=chat,
        max_turns=3,
    )
    assert result["decision"] == "protocol_error" and result["reason"]
    assert result["confirmed_indices"] == []
    assert result["turns"] == 1 and result["tokens_total"] == 145
    assert json.loads((tmp_path / "review_result.json").read_text()) == result
