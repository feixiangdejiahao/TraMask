"""Minimal strictly-blind pre-execution Oracle with on-demand `base_commit` read-only tools.

Supports atomic combination probes (`stage3_atomic_test`) and historical standalone scripts
(`host_reobserve`), strictly pinned to `base_commit` (seeded with blind-safe `base_safe_files`
hints from `discovered_context.json`).
"""

from __future__ import annotations

import concurrent.futures
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from .agent_tools import BASE_READ_TOOLS, execute_base_tool_call, parse_terminal_reply
from .artifacts import write_json
from .contracts import VALID_CONTRACT_OPS, validate_contract
from .probe import annotate_sequential_logs

MINIMAL_ORACLE_SYSTEM = """You are a strict, neutral software specification engineer performing **pre-execution** test oracle inference.

You are given:
- `ISSUE SPECIFICATION`: the normative public contract.
- `BASE REPO FILE HINTS`: repo paths that existed in the pre-patch `base` commit (you may inspect them on demand with `read_base_file` / `search_base_repo` if needed).
- `TEST UNDER EVALUATION`: a standalone zero-assertion test (either an atomic combination test returning one JSON object, or a standalone script logging sequential outputs). Its runtime output is strictly withheld.

You have 3 tools pinned strictly to the pre-patch `base` commit:
- `read_base_file(path, start_line, end_line)`: inspect pre-patch source, signatures, defaults, or helpers when the test relies on pre-existing repository behavior not fully spelled out in `ISSUE SPECIFICATION`.
- `search_base_repo(pattern, path_prefix)`: `git grep -n -E` on `base` to locate pre-patch defaults or definitions.
- `submit_oracle_verdict(verdict, reason, contracts)`: **terminal tool** to submit your final pre-execution verdict (`"predict"` or `"abstain"`) and frozen contracts.
If `ISSUE SPECIFICATION` and the test code already determine the required contracts unambiguously, call `submit_oracle_verdict` directly on turn 1 without wasting lookup calls. Otherwise do 1–3 targeted lookups (you may batch parallel calls) and then call `submit_oracle_verdict`.

RULES:
1. Predict 1–6 concise, mechanically checkable `contracts` that **EVERY** spec-compliant implementation MUST satisfy when this test runs (prioritizing core computed values/behaviors over redundant flags); OR submit `verdict: "abstain"` if the test is malformed/unrelated to `ISSUE SPECIFICATION` or no outcome is unambiguously determined.
2. Stay strictly neutral: do NOT invent requirements absent from `ISSUE SPECIFICATION` and the pre-patch `base` codebase.
3. Capture & serialization rules:
   - `path: []` points DIRECTLY to the captured JSON value (never prefix with `"value"` unless the returned object literally has a `"value"` key).
   - Booleans serialize as JSON `true`/`false`; Python `set`/`frozenset` as sorted JSON arrays; `bytes`/`Uint8Array` as `{"__ew_bytes": [...]}`; top-level or array-element JS `undefined` as `{"__ew_undefined": true}` (object properties whose value is `undefined` are omitted as in `JSON.stringify`); `Error`/`Exception` as `{"__ew_error": true, "name": ..., "message": ..., ...ownEnumerableProps}`.
   - For standalone `console.log`/`print` scripts: `path: []` is the JSON array of calls in execution order (1-arg call appends `x`; multi-arg `print(a, b)` appends `[a, b]`). When `[log #k]` annotations are present, `path: [k]` matches log `k` (or use `json_contains`/`json_not_contains` on `path: []`).
4. Allowed `contract.op`:
   - `equals`, `not_equals`: exact JSON-typed value equality at `path`.
   - `contains`, `not_contains`: literal substring on strings, exact element on arrays, or exact key on objects.
   - `json_contains`, `json_not_contains`: match one nonempty string or a list of them on the JSON serialization (raw text for strings). A bare word must be a whole token (e.g. "a" does not match "feature"). All must occur for inclusion, none for exclusion.
   - `has_path`: requires a nonempty path. Omit `value` for existence only; `value: null` requires explicit null. Other field predicates are ungraded on missing paths.
   - `length_equals`: exact length of list/string/dict at `path`.
   - `throws`, `returns`: use `path: []` without `value` to check an uncaught exception or normal completion. If the spec requires normal completion and the test could throw, include a single `returns`. Field predicates are ungraded if the test throws. For caught errors, check a returned error field directly.
5. Precision & anti-false-positive invariants:
   - NEVER assert unspecified error-message wording, object `repr` formatting, timestamps, temp filenames, unspecified internal fields, or whether stripping a path prefix keeps or drops an adjacent `/` separator (`/a/b` vs `a/b`) unless explicitly mandated.
   - **Bug-statement polarity check**: if `ISSUE SPECIFICATION` describes an existing defect in `"X instead of Y"` / `"currently does X"` form and `base` already exhibits `X`, `X` is the bug to be **fixed** to `Y`, NOT a requirement to preserve `X`.
   - **No exact full-array `equals` shortcut for exclusion/tracking lists**: when `ISSUE SPECIFICATION` forbids over-tracking, extra leakage, or forbidden entries in a runtime-collected list/set/dict without exhaustively banning legal implicit entries or ordering, ALWAYS use `contains`/`json_contains` (required items) paired with `not_contains`/`json_not_contains` (disallowed items) instead of exact full-list `equals`.
   - When `ISSUE SPECIFICATION` explicitly mandates a specific datum/identifier in a returned value or error, assert that datum directly (`json_contains`) instead of a vacuous `not_equals null` / `not_equals 0`.
   - Every contract MUST include a verbatim contiguous substring (`>= 8` chars) from `ISSUE SPECIFICATION` in `issue_quote`.

Call `submit_oracle_verdict` when ready."""


ORACLE_BASE_TOOLS = [
    *BASE_READ_TOOLS,
    {
        "type": "function",
        "function": {
            "name": "submit_oracle_verdict",
            "description": "Submit the final pre-execution Oracle verdict and mechanically checkable contracts.",
            "parameters": {
                "type": "object",
                "properties": {
                    "verdict": {"type": "string", "enum": ["predict", "abstain"]},
                    "reason": {"type": "string", "description": "1-2 sentence neutral justification grounded in issue/base repo."},
                    "contracts": {
                        "type": "array",
                        "maxItems": 6,
                        "items": {
                            "type": "object",
                            "properties": {
                                "op": {
                                    "type": "string",
                                    "enum": sorted(VALID_CONTRACT_OPS),
                                },
                                "path": {"type": "array", "items": {"anyOf": [
                                    {"type": "string"}, {"type": "integer", "minimum": 0},
                                ]}},
                                "value": {},
                                "issue_quote": {"type": "string"},
                            },
                            "required": ["op", "path", "issue_quote"],
                        },
                    },
                },
                "required": ["verdict", "reason", "contracts"],
            },
        },
    },
]


def build_minimal_oracle_user_prompt(
    *,
    issue_text: str,
    base_safe_files: list[str],
    test_kind: str,
    test_path: str,
    test_code: str,
) -> str:
    """Build the KV-cache-friendly prompt for the supported standalone test forms."""
    lang = "python" if str(test_path or "").endswith(".py") else "ts"
    hints_block = (
        "\n".join(f"- {p}" for p in base_safe_files[:20])
        if base_safe_files
        else "(none — use `search_base_repo` if you need pre-patch signatures)"
    )
    parts = [
        f"=== ISSUE SPECIFICATION ===\n{issue_text}",
        f"=== BASE REPO FILE HINTS (pre-patch files available via read_base_file) ===\n{hints_block}",
    ]

    if test_kind == "host_reobserve":
        reobs_code, n_seq = annotate_sequential_logs(test_code.strip(), is_python=(lang == "python"))
        idx_rule = (
            "- Each sequential log call is annotated with `[log #k]`, matching `path: [k]` "
            "(for multi-arg `print(a, b)`, `b` is at `path: [k, 1]`). Use `path: [k]`/`[k, 1]` or `json_contains`/`json_not_contains` on `path: []`.\n"
            if n_seq > 0
            else "- Do NOT guess fragile absolute indices in scripts with loops/branches — use `json_contains`/`json_not_contains` on `path: []`.\n"
        )
        parts.append(
            f"=== STANDALONE TEST SCRIPT ({test_path}) ===\n"
            f"```{lang}\n{reobs_code}\n```\n\n"
            "=== CAPTURE NOTES (runtime output withheld) ===\n"
            f"{idx_rule}"
            "- Never match static header banners; check computed values, rendered outputs, or spec-mandated errors."
        )
    else:
        parts.append(
            f"=== ATOMIC COMBINATION TEST ({test_path}) ===\n"
            f"```{lang}\n{test_code.strip()}\n```\n\n"
            "=== CAPTURE NOTES (runtime output withheld) ===\n"
            "- `path: []` points DIRECTLY to the JSON value returned by `return { ... }` above (or `outcome: threw` if an exception is raised).\n"
            "- Predict 1–6 fine-grained contracts (1 per spec-determined key in the returned object; prioritize core values/statuses over redundant booleans)."
        )
    return "\n\n".join(parts)


def _oracle_error(reason: str, raw_verdict: Any = None) -> dict[str, Any]:
    return {
        "verdict": "protocol_error",
        "raw_verdict": raw_verdict,
        "reason": reason,
        "valid_contracts": [],
        "invalid_reasons": [reason],
    }


def parse_oracle_verdict(response: dict[str, Any], issue_text: str) -> dict[str, Any] | None:
    """Validate a live or archived Oracle turn. None denotes a lookup, never an abstention."""
    try:
        reply = parse_terminal_reply(response, "submit_oracle_verdict")
    except ValueError as exc:
        return _oracle_error(str(exc))
    if reply is None:
        return None

    verdict = reply.get("verdict")
    reason = reply.get("reason")
    contracts = reply.get("contracts")
    if verdict not in ("predict", "abstain"):
        return _oracle_error("invalid_verdict", verdict)
    if not isinstance(reason, str) or not reason.strip():
        return _oracle_error("missing_reason", verdict)
    if not isinstance(contracts, list):
        return _oracle_error("invalid_contracts", verdict)
    if (verdict == "predict" and not 1 <= len(contracts) <= 6) or (verdict == "abstain" and contracts):
        return _oracle_error("invalid_contract_count", verdict)

    valid_contracts = []
    invalid_reasons = []
    for contract in contracts:
        ok, error = validate_contract(contract, issue_text)
        if ok:
            valid_contracts.append(contract)
        else:
            invalid_reasons.append(error)
    return {
        "verdict": verdict if verdict == "abstain" or valid_contracts else "protocol_error",
        "raw_verdict": verdict,
        "reason": reason,
        "valid_contracts": valid_contracts,
        "invalid_reasons": invalid_reasons,
    }


def run_minimal_oracle(
    *,
    issue_text: str,
    base_safe_files: list[str],
    test_kind: str,
    test_path: str,
    test_code: str,
    out_dir: Path,
    read_base_lines: Callable[[str, int, int], str],
    search_base_repo: Callable[[str, str], str],
    chat_turn_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]] | None, Path, str, bool], dict[str, Any]],
    max_turns: int = 6,
) -> dict[str, Any]:
    """Run the strictly-blind minimal Oracle with constant `base_commit` tools + `submit_oracle_verdict`."""
    if max_turns < 1:
        raise ValueError("Oracle requires at least one turn")
    t0 = time.monotonic()
    out_dir.mkdir(parents=True, exist_ok=True)
    user_prompt = build_minimal_oracle_user_prompt(
        issue_text=issue_text,
        base_safe_files=base_safe_files,
        test_kind=test_kind,
        test_path=test_path,
        test_code=test_code,
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": MINIMAL_ORACLE_SYSTEM},
        {"role": "user", "content": user_prompt},
    ]

    tot_prompt = tot_cached = tot_comp = tot_toks = tool_calls_used = turns_used = 0
    base_files_read: list[str] = []
    base_searches: list[str] = []
    read_cap = max(1, max_turns - 2)

    for turn in range(1, max_turns + 1):
        turns_used = turn
        raw = chat_turn_fn(messages, ORACLE_BASE_TOOLS, out_dir, f"turn_{turn:02d}", False)
        usage = raw.get("usage") or {}
        tot_prompt += int(usage.get("prompt_tokens") or 0)
        tot_cached += int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        tot_comp += int(usage.get("completion_tokens") or 0)
        tot_toks += int(usage.get("total_tokens") or 0)

        verdict = parse_oracle_verdict(raw, issue_text)
        if verdict is not None:
            break

        if turn == max_turns:
            verdict = _oracle_error("max_turns_exhausted")
            break

        msg = raw["choices"][0]["message"]
        tcalls = msg["tool_calls"]
        entry = {"role": "assistant", "content": msg.get("content") or "", "tool_calls": tcalls}
        if msg.get("reasoning_content") is not None:
            entry["reasoning_content"] = msg["reasoning_content"]
        messages.append(entry)

        gate_msg = f"PHASE_GATE: base-repo lookup budget reached (turn {turn}/{max_turns}). Call `submit_oracle_verdict` now."
        execute = partial(
            execute_base_tool_call,
            read_base_lines=read_base_lines,
            search_base_repo=search_base_repo,
            lookup_blocked=turn > read_cap,
            phase_gate_msg=gate_msg,
        )

        if len(tcalls) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tcalls), 4)) as tpool:
                results = list(tpool.map(execute, tcalls))
        else:
            results = [execute(tcalls[0])]

        for tc_id, tool_out, meta in results:
            tool_calls_used += 1
            if meta.get("file_read"):
                base_files_read.append(meta["file_read"])
            if meta.get("search"):
                base_searches.append(meta["search"])

        footer = (
            f"\n[BUDGET: turn {turn}/{max_turns} — lookup budget finished; call `submit_oracle_verdict` on your NEXT turn.]"
            if turn >= read_cap
            else f"\n[budget: turn {turn}/{max_turns}, lookups_left {read_cap - turn}]"
        )
        for idx_r, (tc_id, tool_out, _meta) in enumerate(results):
            messages.append({
                "role": "tool",
                "tool_call_id": tc_id,
                "content": tool_out + (footer if idx_r == len(results) - 1 else ""),
            })

    result = {
        **verdict,
        "turns": turns_used,
        "tool_calls": tool_calls_used,
        "base_files_read": base_files_read,
        "base_searches": base_searches,
        "tokens_prompt": tot_prompt,
        "tokens_cached": tot_cached,
        "tokens_completion": tot_comp,
        "tokens_total": tot_toks,
        "wall_seconds": round(time.monotonic() - t0, 2),
    }
    write_json(out_dir / "oracle_result.json", result)
    return result
