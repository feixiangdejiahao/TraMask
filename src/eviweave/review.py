"""Minimal 3-principle Review Gate (`∃ I* ⊨ S`) with on-demand `base_commit` tools + `base_anchor`.

Subtracted legacy complexity:
- Replaces the 65-line `(a)-(j)` symptom checklist in `AMBIGUITY_GATE_SYSTEM` with 3 first-principles rules.
- Replaces static `CaseContextIndex` truncation with the same read-only `base_commit` tools
  (`read_base_file`, `search_base_repo`) + terminal tool `submit_review_decision` (constant `tools` array).
- Strictly blind to `submitted_patch` implementation and `reference`.
"""

from __future__ import annotations

import concurrent.futures
import json
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from .agent_tools import BASE_READ_TOOLS, execute_base_tool_call, parse_terminal_reply
from .artifacts import write_json

SLIM_REVIEW_SYSTEM = """You are a strict, neutral software specification judge auditing failing pre-execution contract(s) for ONE test.

You are given:
- `ISSUE SPECIFICATION`: the binding public contract.
- `BASE REPO FILE HINTS`: pre-patch files that exist in `base` (inspect on demand via `read_base_file` / `search_base_repo` whenever needed; NEVER guess pre-patch behavior from memory).
- `TEST UNDER AUDIT`: the executed test code, its observed runtime `new_test_output`, and the failing frozen contract(s) (indexed `0..m-1`).
- `BASE COMMIT RUNTIME OBSERVATION` (when provided): runtime output of the exact same test on pre-patch `base` (`base_test_output`, `base_equals_new`).

You have 3 tools pinned strictly to the pre-patch `base` commit:
- `read_base_file(path, start_line, end_line)`: inspect pre-patch source, defaults, wrapper/serialization shapes, or existing tests.
- `search_base_repo(pattern, path_prefix)`: `git grep -n -E` on `base`.
- `submit_review_decision(...)`: **terminal tool** to submit your final per-contract audit and decision.
If `ISSUE SPECIFICATION`, the test code, and `new_test_output` already make the audit clear (e.g., an obvious path/type/typo mismatch in the contract OR a direct unambiguous contradiction of a literal spec clause), call `submit_review_decision` directly on turn 1.

THREE CORE PRINCIPLES:
1. **Strict Neutrality (No Benchmark Prior)**:
   - Many failing pre-execution contracts come from contract path/type/typo errors, miscounted test fixtures, or over-strict assumptions on completely compliant implementations.
   - NEVER assume "the implementation probably has a bug". If a concrete compliant witness explains `new_test_output` without contradicting a literal clause of `ISSUE SPECIFICATION` (or verified `base` code), you MUST `withhold`.
2. **Symmetrically Grounded Execution Trace**:
   - Trace the test statements chronologically against `new_test_output` (and verify any pre-existing API/default/wrapper/count via `read_base_file`/`search_base_repo` rather than memory).
   - Catch contract or test-side defects cleanly: wrong JSON `path` or scalar-vs-array/dict shape, expected literal typo, miscounted test fixtures/inputs, unverified test-side setup/lifecycle/mutability assumptions, or unspecified ordering/formatting/wording.
   - Symmetrically, NEVER invent speculative unshown quirks to excuse violating an explicit, unambiguous requirement of `ISSUE SPECIFICATION`.
3. **Per-Contract Existential Witness (`∃ I* ⊨ S`) & `base_anchor` Positive Witness**:
   - Audit EVERY failing contract index independently: *"Could a strictly spec-compliant implementation `I*` obeying `ISSUE SPECIFICATION` and verified `base` conventions legally produce `new_test_output`?"*
   - **Internal spec tension -> `withhold`**: If two literal clauses of `ISSUE SPECIFICATION` are in defensible scope/priority tension on the tested boundary (e.g., a global default/off clause vs. an unconditional feature clause), and `new_test_output` faithfully satisfies one defensible reading, that reading IS a valid `I* ⊨ S` witness — you MUST `withhold` (never gamble on `"I lean toward reading A"`).
   - **Bug-statement polarity check**: Verify whether a quoted clause is a **defect description** (`"X instead of Y"` where `base` already exhibits `X`) rather than a target requirement; fixing `X` to `Y` is compliant behavior, NOT a regression against `base`.
   - **Path-prefix separator freedom**: Withhold contracts that fail solely on whether stripping a path prefix keeps or drops an adjacent `/` separator when `ISSUE SPECIFICATION` does not specify it.
   - **Positive `base_anchor` witness**: If `base_test_output` already exhibits a pre-existing wrapper, field set, ordering, default, or convention that `ISSUE SPECIFICATION` does not explicitly require changing, treat it as binding pre-patch behavior (`withhold` any contract whose sole mismatch is that convention). Conversely, when the test cleanly exercises a NEW spec-mandated feature/flag/option absent from `base`, `base_equals_new: true` can reflect a missing/broken new feature rather than a compliant baseline — judge strictly against literal spec clauses.
   - A test may have BOTH an over-strict/wrong-shape failing contract (`"withhold"`) AND a genuine semantic/behavioral failing contract (`"confirm"`). Return `confirm_alarm` ONLY IF `test_defect_explains_output` is `false` AND at least one failing contract has `verdict: "confirm"`, setting `confirmed_index` to the most direct semantic `"confirm"` contract.

Audit each index exactly once. For `withhold`, give a compliant witness for each contract and set `confirmed_index` to -1. Call `submit_review_decision` alone when ready."""


REVIEW_BASE_TOOLS = [
    *BASE_READ_TOOLS,
    {
        "type": "function",
        "function": {
            "name": "submit_review_decision",
            "description": "Submit the final per-contract existential-witness audit and confirm_alarm/withhold decision.",
            "parameters": {
                "type": "object",
                "properties": {
                    "test_defect_explains_output": {
                        "type": "boolean",
                        "description": "True only if a test-side setup/API-usage defect explains the failure across all failing contracts.",
                    },
                    "test_audit_note": {
                        "type": "string",
                        "description": "1 concise sentence tracing test execution vs new_test_output.",
                    },
                    "contract_audits": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "index": {"type": "integer"},
                                "verdict": {"type": "string", "enum": ["confirm", "withhold"]},
                                "compliant_witness": {
                                    "type": "string",
                                    "description": "Concise compliant witness if withhold, else empty string.",
                                },
                            },
                            "required": ["index", "verdict", "compliant_witness"],
                        },
                    },
                    "decision": {"type": "string", "enum": ["confirm_alarm", "withhold"]},
                    "confirmed_index": {
                        "type": "integer",
                        "description": "Index of the confirmed failing contract (required when decision == confirm_alarm, else -1).",
                    },
                    "reason": {
                        "type": "string",
                        "description": "1-2 concise sentences citing literal issue/base clauses and observed output.",
                    },
                },
                "required": [
                    "test_defect_explains_output",
                    "test_audit_note",
                    "contract_audits",
                    "decision",
                    "confirmed_index",
                    "reason",
                ],
            },
        },
    },
]


def build_slim_review_user_prompt(
    *,
    issue_text: str,
    base_safe_files: list[str],
    test_path: str,
    test_code: str,
    delivered_ev: dict[str, Any] | None,
    failing_contracts: list[dict[str, Any]],
    tested_interaction: str = "",
    base_ev: dict[str, Any] | None = None,
    base_equals_new: bool | None = None,
) -> str:
    lang = "python" if str(test_path or "").endswith(".py") else "ts"
    hints = (
        "\n".join(f"- {p}" for p in base_safe_files[:20])
        if base_safe_files
        else "(none — use `search_base_repo` if needed)"
    )
    parts = [
        f"=== ISSUE SPECIFICATION ===\n{issue_text}",
        f"=== BASE REPO FILE HINTS (pre-patch files available via read_base_file) ===\n{hints}",
    ]
    scope = f"Tested interaction: {tested_interaction}\n" if tested_interaction else ""
    parts.append(
        f"=== TEST UNDER AUDIT ({test_path}) ===\n"
        f"{scope}```{lang}\n{test_code}\n```"
    )
    parts.append(
        "=== OBSERVED RUNTIME OUTPUT (`new_test_output`) ===\n"
        + json.dumps(delivered_ev, ensure_ascii=False, indent=2)
    )
    if base_ev is not None:
        parts.append(
            "=== BASE COMMIT RUNTIME OBSERVATION (`base_anchor`, pre-patch repo) ===\n"
            + f"base_equals_new: {bool(base_equals_new)}\n"
            + json.dumps(base_ev, ensure_ascii=False, indent=2)
        )

    fc_lines: list[str] = []
    for idx, item in enumerate(failing_contracts):
        ct = item["contract"]
        chk = item["check"]
        expected = json.dumps(ct["value"], ensure_ascii=False) if "value" in ct else "<omitted>"
        fc_lines.append(
            f"[{idx}] op={ct.get('op')} path={json.dumps(ct.get('path', []))} "
            f"expected={expected} "
            f"| quote={json.dumps(ct.get('issue_quote', ''), ensure_ascii=False)} "
            f"| eval_reason={chk.get('reason', '')}"
        )
    parts.append(
        f"=== FAILING FROZEN CONTRACTS (0..{len(failing_contracts) - 1}) ===\n"
        + "\n".join(fc_lines)
        + "\n\nAudit each failing contract index independently and call `submit_review_decision`."
    )
    return "\n\n".join(parts)


def _protocol_error(reason: str) -> dict[str, Any]:
    """The raw submission stays in turn_NN_response.json. No audit is eligible for scoring."""
    return {
        "decision": "protocol_error",
        "confirmed_index": -1,
        "confirmed_indices": [],
        "test_defect_explains_output": None,
        "test_audit_note": None,
        "contract_audits": [],
        "reason": reason,
    }


def normalize_review_decision(reply: dict[str, Any], num_failing: int) -> dict[str, Any]:
    """Validate the complete audit against the original, ordered failing contracts."""
    defect = reply.get("test_defect_explains_output")
    if not isinstance(defect, bool):
        return _protocol_error("test_defect_explains_output must be a boolean")
    for field in ("test_audit_note", "reason"):
        if not isinstance(reply.get(field), str) or not reply[field].strip():
            return _protocol_error(f"{field} must be a nonempty string")

    audits = reply.get("contract_audits")
    if not isinstance(audits, list) or len(audits) != num_failing:
        return _protocol_error(f"expected exactly {num_failing} contract audits")
    seen: set[int] = set()
    confirmed: list[int] = []
    for audit in audits:
        if not isinstance(audit, dict):
            return _protocol_error("contract audit must be an object")
        index = audit.get("index")
        if type(index) is not int or not 0 <= index < num_failing or index in seen:
            return _protocol_error(f"invalid or duplicate audit index: {index!r}")
        seen.add(index)
        verdict = audit.get("verdict")
        if verdict not in ("confirm", "withhold"):
            return _protocol_error(f"invalid verdict for index {index}")
        witness = audit.get("compliant_witness")
        if not isinstance(witness, str) or bool(witness.strip()) != (verdict == "withhold"):
            return _protocol_error(f"inconsistent compliant_witness for index {index}")
        if verdict == "confirm":
            confirmed.append(index)

    decision = reply.get("decision")
    primary = reply.get("confirmed_index")
    if type(primary) is not int:
        return _protocol_error("confirmed_index must be an integer")
    if decision == "confirm_alarm":
        if defect or primary not in confirmed:
            return _protocol_error("confirm_alarm requires a defect-free test and a confirmed primary index")
    elif decision == "withhold":
        if confirmed or primary != -1:
            return _protocol_error("withhold requires no confirmed audits and confirmed_index=-1")
    else:
        return _protocol_error("invalid review decision")

    return {
        "decision": decision,
        "confirmed_index": primary,
        "confirmed_indices": sorted(confirmed),
        "test_defect_explains_output": defect,
        "test_audit_note": reply["test_audit_note"],
        "contract_audits": audits,
        "reason": reply["reason"],
    }


def parse_review_response(response: dict[str, Any], num_failing: int) -> dict[str, Any] | None:
    """Apply identical rules to live and archived turns. Only lookups return None."""
    try:
        reply = parse_terminal_reply(response, "submit_review_decision")
    except ValueError as exc:
        return _protocol_error(str(exc))
    return None if reply is None else normalize_review_decision(reply, num_failing)


def run_slim_review(
    *,
    issue_text: str,
    base_safe_files: list[str],
    test_path: str,
    test_code: str,
    delivered_ev: dict[str, Any] | None,
    failing_contracts: list[dict[str, Any]],
    out_dir: Path,
    read_base_lines: Callable[[str, int, int], str],
    search_base_repo: Callable[[str, str], str],
    chat_turn_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]] | None, Path, str, bool], dict[str, Any]],
    tested_interaction: str = "",
    base_ev: dict[str, Any] | None = None,
    base_equals_new: bool | None = None,
    max_turns: int = 5,
) -> dict[str, Any]:
    """Run the 3-principle blind Review Gate with constant `base_commit` tools + `submit_review_decision`."""
    if not failing_contracts or max_turns < 1:
        raise ValueError("review requires failing contracts and at least one turn")
    t0 = time.monotonic()
    out_dir.mkdir(parents=True, exist_ok=True)
    user_prompt = build_slim_review_user_prompt(
        issue_text=issue_text,
        base_safe_files=base_safe_files,
        test_path=test_path,
        test_code=test_code,
        delivered_ev=delivered_ev,
        failing_contracts=failing_contracts,
        tested_interaction=tested_interaction,
        base_ev=base_ev,
        base_equals_new=base_equals_new,
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SLIM_REVIEW_SYSTEM},
        {"role": "user", "content": user_prompt},
    ]

    tot_p = tot_c = tot_o = tot_t = tool_n = turns_used = 0
    base_files_read: list[str] = []
    read_cap = max(1, max_turns - 2)

    for turn in range(1, max_turns + 1):
        turns_used = turn
        raw = chat_turn_fn(messages, REVIEW_BASE_TOOLS, out_dir, f"turn_{turn:02d}", False)
        u = raw.get("usage") or {}
        tot_p += int(u.get("prompt_tokens") or 0)
        tot_c += int((u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        tot_o += int(u.get("completion_tokens") or 0)
        tot_t += int(u.get("total_tokens") or 0)

        norm = parse_review_response(raw, len(failing_contracts))
        if norm is not None:
            break
        if turn == max_turns:
            norm = _protocol_error("max_turns_exhausted")
            break

        msg = raw["choices"][0]["message"]
        tcalls = msg["tool_calls"]
        entry = {"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcalls}
        if msg.get("reasoning_content") is not None:
            entry["reasoning_content"] = msg["reasoning_content"]
        messages.append(entry)

        blocked = turn > read_cap
        gate_msg = f"PHASE_GATE: lookup budget reached (turn {turn}/{max_turns}). Call `submit_review_decision` now."

        execute = partial(
            execute_base_tool_call,
            read_base_lines=read_base_lines,
            search_base_repo=search_base_repo,
            lookup_blocked=blocked,
            phase_gate_msg=gate_msg,
        )

        if len(tcalls) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tcalls), 4)) as tp:
                results = list(tp.map(execute, tcalls))
        else:
            results = [execute(tcalls[0])]

        footer = (
            f"\n[BUDGET: turn {turn}/{max_turns} — lookup budget finished; call `submit_review_decision` on your NEXT turn.]"
            if turn >= read_cap
            else f"\n[budget: turn {turn}/{max_turns}, lookups_left {read_cap - turn}]"
        )
        for idx_r, (tid, out_s, meta) in enumerate(results):
            tool_n += 1
            if meta.get("file_read"):
                base_files_read.append(meta["file_read"])
            messages.append({"role": "tool", "tool_call_id": tid, "content": out_s + (footer if idx_r == len(results) - 1 else "")})

    result = {
        **norm,
        "turns": turns_used,
        "tool_calls": tool_n,
        "base_files_read": base_files_read,
        "base_anchor_used": base_ev is not None,
        "base_equals_new": base_equals_new,
        "tokens_prompt": tot_p,
        "tokens_cached": tot_c,
        "tokens_completion": tot_o,
        "tokens_total": tot_t,
        "wall_seconds": round(time.monotonic() - t0, 2),
    }
    write_json(out_dir / "review_result.json", result)
    return result
