"""Tests for `eviweave.oracle` (minimal blind Oracle with on-demand base_commit tools)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eviweave.oracle import (
    MINIMAL_ORACLE_SYSTEM,
    build_minimal_oracle_user_prompt,
    parse_oracle_verdict,
    run_minimal_oracle,
)
from research.v6_host_graft_20261206.evaluation import grade_oracle_contracts


def test_minimal_oracle_rejects_legacy_relational_ops_and_uses_base_tools(tmp_path: Path):
    issue = "Implement `compute(x)` so that negative inputs return 0 and positive inputs return x * 2."
    prompt = build_minimal_oracle_user_prompt(
        issue_text=issue,
        base_safe_files=["src/math.py"],
        test_kind="stage3_atomic_test",
        test_path="/app/tests/test_x.py",
        test_code="return {'neg': compute(-3), 'pos': compute(4)}",
    )
    assert "src/math.py" in prompt
    assert "equals_host" not in prompt

    calls = {"n": 0}
    seen_tools_args: list[bool] = []

    def _chat(messages, tools, out_dir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
        calls["n"] += 1
        seen_tools_args.append(bool(tools))
        if calls["n"] == 1:
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "read_base_file",
                                "arguments": json.dumps({"path": "src/math.py", "start_line": 1, "end_line": 40}),
                            },
                        }],
                    }
                }],
                "usage": {"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230, "prompt_tokens_details": {"cached_tokens": 100}},
            }
        # Turn 2: return 1 disallowed `equals_host` + 2 valid contracts
        reply = {
            "verdict": "predict",
            "reason": "Checked base signature and spec.",
            "contracts": [
                {"op": "equals_host", "path": ["neg"], "value": None, "issue_quote": "negative inputs return 0"},
                {"op": "equals", "path": ["neg"], "value": 0, "issue_quote": "negative inputs return 0"},
                {"op": "equals", "path": ["pos"], "value": 8, "issue_quote": "positive inputs return x * 2"},
            ],
        }
        return {
            "choices": [{"message": {"role": "assistant", "content": json.dumps(reply)}}],
            "usage": {"prompt_tokens": 350, "completion_tokens": 60, "total_tokens": 410, "prompt_tokens_details": {"cached_tokens": 250}},
        }

    res = run_minimal_oracle(
        issue_text=issue,
        base_safe_files=["src/math.py"],
        test_kind="stage3_atomic_test",
        test_path="/app/tests/test_x.py",
        test_code="return {'neg': compute(-3), 'pos': compute(4)}",
        out_dir=tmp_path / "oracle_case",
        read_base_lines=lambda p, s, e: f"FILE {p}: def compute(x): ...",
        search_base_repo=lambda pat, pfx: "(0 matches)",
        chat_turn_fn=_chat,
        max_turns=4,
    )
    assert res["verdict"] == "predict"
    assert res["turns"] == 2
    assert res["tool_calls"] == 1
    assert res["base_files_read"] == ["src/math.py:1-40"]
    assert len(res["valid_contracts"]) == 2
    assert res["invalid_reasons"] == ["disallowed_op:equals_host"]
    assert (tmp_path / "oracle_case" / "oracle_result.json").is_file()

    # Grade: delivered fails `neg` (-3 != 0), reference passes both -> revealed_gap!
    g_tp = grade_oracle_contracts(
        contracts=res["valid_contracts"],
        delivered_ev={"outcome": "returned", "value": {"neg": -3, "pos": 8}},
        reference_ev={"outcome": "returned", "value": {"neg": 0, "pos": 8}},
        ref_valid=True,
    )
    assert g_tp["delivered_alarm"] is True
    assert g_tp["criterion"] == "revealed_gap"

    # Grade: both fail -> both_fail!
    g_bf = grade_oracle_contracts(
        contracts=res["valid_contracts"],
        delivered_ev={"outcome": "returned", "value": {"neg": -3, "pos": 8}},
        reference_ev={"outcome": "returned", "value": {"neg": -1, "pos": 8}},
        ref_valid=True,
    )
    assert g_bf["delivered_alarm"] is True
    assert g_bf["criterion"] == "both_fail"


def test_minimal_oracle_terminal_tool_and_phase_gate_keeps_tools_constant(tmp_path: Path):
    issue = "Feature X must return ok=true when enabled."
    calls = {"n": 0}
    flags: list[tuple[bool, bool]] = []
    seen_tool_msgs: list[str] = []

    def _chat(messages, tools, out_dir: Path, turn_tag: str, json_object: bool) -> dict[str, Any]:
        calls["n"] += 1
        flags.append((bool(tools), json_object))
        for m in messages:
            if m.get("role") == "tool":
                seen_tool_msgs.append(str(m.get("content")))
        if calls["n"] in (1, 2):
            return {
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{
                            "id": f"s{calls['n']}",
                            "type": "function",
                            "function": {"name": "search_base_repo", "arguments": json.dumps({"pattern": "Feature"})},
                        }],
                    }
                }],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110},
            }
        # Turn 3: submit via `submit_oracle_verdict` terminal tool
        return {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "sub1",
                        "type": "function",
                        "function": {
                            "name": "submit_oracle_verdict",
                            "arguments": json.dumps({
                                "verdict": "predict",
                                "reason": "ok must be true",
                                "contracts": [{"op": "equals", "path": ["ok"], "value": True, "issue_quote": "must return ok=true"}],
                            }),
                        },
                    }],
                }
            }],
            "usage": {"prompt_tokens": 150, "completion_tokens": 25, "total_tokens": 175},
        }

    # max_turns=3 -> read_cap=1; turn 1 runs search, turn 2 hits PHASE_GATE, turn 3 calls submit_oracle_verdict!
    res = run_minimal_oracle(
        issue_text=issue,
        base_safe_files=[],
        test_kind="stage3_atomic_test",
        test_path="/app/test.ts",
        test_code="return { ok: true };",
        out_dir=tmp_path / "oracle_final",
        read_base_lines=lambda p, s, e: "",
        search_base_repo=lambda pat, pfx: "src/a.ts:1:Feature",
        chat_turn_fn=_chat,
        max_turns=3,
    )
    assert flags == [(True, False), (True, False), (True, False)]
    assert any("PHASE_GATE:" in m for m in seen_tool_msgs)
    assert res["verdict"] == "predict"
    assert len(res["valid_contracts"]) == 1
    assert res["turns"] == 3


def test_oracle_prompt_keeps_whole_issue_and_probe():
    assert "Bug-statement polarity check" in MINIMAL_ORACLE_SYSTEM
    assert "adjacent `/` separator" in MINIMAL_ORACLE_SYSTEM
    prompt = build_minimal_oracle_user_prompt(
        issue_text=("detail " * 800) + "the last requirement",
        base_safe_files=[],
        test_kind="stage3_atomic_test",
        test_path="/app/test.py",
        test_code=("# comment\n" * 700) + "return {'final': compute()}",
    )
    assert "the last requirement" in prompt
    assert "return {'final': compute()}" in prompt


@pytest.mark.parametrize("content", ["", "Thinking in prose without tool call", '{"verdict":"predict","reason":'])
def test_malformed_oracle_stops_without_repair_and_preserves_telemetry(tmp_path: Path, content: str):
    def chat(messages, tools, out_dir, turn_tag, json_object):
        return {
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }

    res = run_minimal_oracle(
        issue_text="Function must return x=1.",
        base_safe_files=[],
        test_kind="stage3_atomic_test",
        test_path="/app/test.py",
        test_code="return {'x': 1}",
        out_dir=tmp_path,
        read_base_lines=lambda p, s, e: "",
        search_base_repo=lambda pat, pfx: "",
        chat_turn_fn=chat,
        max_turns=2,
    )
    assert res["verdict"] == "protocol_error"
    assert res["valid_contracts"] == [] and res["invalid_reasons"]
    assert res["turns"] == 1 and res["tokens_total"] == 60


def test_oracle_terminal_protocol_distinguishes_abstention_and_bad_predictions():
    issue = "Function must return x=1."
    contract = {"op": "equals", "path": ["x"], "value": 1, "issue_quote": issue}

    def parse(args: str):
        tool = {"function": {"name": "submit_oracle_verdict", "arguments": args}}
        return parse_oracle_verdict({"choices": [{"message": {"tool_calls": [tool]}}]}, issue)

    assert parse('{"verdict":"predict","contracts":[],"reason"')["verdict"] == "protocol_error"
    for contracts in ([], [contract] * 7, [dict(contract, path=[-1])], None):
        invalid = parse(json.dumps({"verdict": "predict", "reason": "guess", "contracts": contracts}))
        assert invalid["verdict"] == "protocol_error" and not invalid["valid_contracts"]
    abstention = parse(json.dumps({"verdict": "abstain", "reason": "unspecified", "contracts": []}))
    assert abstention["verdict"] == "abstain"
