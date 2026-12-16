"""Mechanical JSON-typed contract validation and single-event evaluation."""

from __future__ import annotations

import json
import re
from typing import Any

from .probe import is_stage3_setup_error

VALID_CONTRACT_OPS = frozenset({
    "equals",
    "not_equals",
    "contains",
    "not_contains",
    "json_contains",
    "json_not_contains",
    "has_path",
    "length_equals",
    "throws",
    "returns",
})


def typed_equal(a: Any, b: Any) -> bool:
    """JSON-typed deep equality without Python's `1 == True` / `0 == False` conflation."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(typed_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(typed_equal(a[k], b[k]) for k in a)
    return a == b


def extract_path(val: Any, path: list[Any]) -> tuple[bool, Any]:
    """Traverse a JSON path of string keys and non-bool integer list indices."""
    cur = val
    for step in path:
        if isinstance(step, int) and not isinstance(step, bool) and isinstance(cur, list):
            if 0 <= step < len(cur):
                cur = cur[step]
            else:
                return False, None
        elif isinstance(step, str) and isinstance(cur, dict):
            if step in cur:
                cur = cur[step]
            else:
                return False, None
        else:
            return False, None
    return True, cur


def validate_contract(contract: dict[str, Any], issue_text: str) -> tuple[bool, str]:
    """Mechanically validate a candidate's frozen contract."""
    if not isinstance(contract, dict):
        return False, "contract_not_dict"
    op = str(contract.get("op") or "")
    if op not in VALID_CONTRACT_OPS:
        return False, f"disallowed_op:{op}"
    path = contract.get("path")
    if not isinstance(path, list) or not all(
        isinstance(x, str) or (type(x) is int and x >= 0) for x in path
    ):
        return False, "invalid_path"
    quote = contract.get("issue_quote")
    if not isinstance(quote, str) or len(quote.strip()) < 8:
        return False, "missing_issue_quote"
    norm_issue = " ".join(issue_text.split()).lower()
    norm_quote = " ".join(quote.split()).lower()
    if norm_quote not in norm_issue:
        bt_issue = " ".join(issue_text.replace("`", "").split()).lower()
        bt_quote = " ".join(quote.replace("`", "").split()).lower()
        if len(bt_quote) < 8 or bt_quote not in bt_issue:
            return False, "unmatched_issue_quote"
    if op in ("returns", "throws"):
        if path or "value" in contract:
            return False, "outcome_contract_requires_root_and_no_value"
    elif op == "has_path":
        if not path:
            return False, "missing_path_for_has_path"
    elif "value" not in contract:
        return False, f"missing_value_for_{op}"
    if op == "length_equals":
        v = contract["value"]
        if type(v) is not int or v < 0:
            return False, "invalid_value_for_length_equals"
    if op in ("json_contains", "json_not_contains"):
        v = contract["value"]
        needles = v if isinstance(v, list) else [v]
        if not needles or not all(isinstance(item, str) and item for item in needles):
            return False, "invalid_json_needles"
    return True, "ok"


def _json_match(value: Any, needles: list[str]) -> list[bool]:
    """Match literal JSON fragments, requiring word boundaries for bare tokens."""
    if isinstance(value, str):
        blobs = (value,)
    else:
        blobs = (
            json.dumps(value, ensure_ascii=False, separators=(",", ":")),
            json.dumps(value, ensure_ascii=False),
        )

    def matches(item: str) -> bool:
        if re.fullmatch(r"\w+", item):
            pattern = re.compile(rf"(?<!\w){re.escape(item)}(?!\w)")
            return any(pattern.search(blob) for blob in blobs)
        if isinstance(value, str):
            return item in value
        escaped = json.dumps(item, ensure_ascii=False)[1:-1]
        return any(item in blob or escaped in blob for blob in blobs)

    return [matches(item) for item in needles]


def evaluate_contract(contract: dict[str, Any], event: dict[str, Any] | None) -> dict[str, Any]:
    """Grade only observed predicates. A throw cannot falsify unobserved fields."""
    def ungraded(reason: str) -> dict[str, Any]:
        return {"status": "ungraded", "reason": reason, "event": event}

    if event is None:
        return ungraded("no_event")
    if is_stage3_setup_error(event):
        return ungraded("setup_error")

    op = contract["op"]
    path = contract["path"]
    expected = contract.get("value")
    outcome = event["outcome"]
    if op in ("returns", "throws"):
        passed = outcome == ("returned" if op == "returns" else "threw")
        return {"status": "pass" if passed else "fail", "reason": f"graft_outcome={outcome}", "event": event}
    if outcome == "threw":
        return ungraded("no_return_due_to_exception")

    observed, pv = extract_path(event["value"], path)
    if op == "has_path":
        if not observed:
            return {"status": "fail", "reason": "missing_required_path", "event": event}
        if "value" in contract and not typed_equal(pv, expected):
            return {"status": "fail", "reason": "path_value_mismatch", "event": event}
        return {"status": "pass", "reason": "has_path", "event": event}
    if not observed:
        return ungraded("missing_path")

    reason = f"op={op}"
    if op in ("equals", "not_equals"):
        passed = typed_equal(pv, expected) == (op == "equals")
    elif op in ("contains", "not_contains"):
        if isinstance(pv, (str, dict)) and isinstance(expected, str):
            if isinstance(pv, str) and not expected:
                return ungraded("empty_substring")
            contains = expected in pv
        elif isinstance(pv, list):
            contains = any(typed_equal(x, expected) for x in pv)
        else:
            return ungraded("incompatible_contains_operands")
        passed = contains == (op == "contains")
    elif op in ("json_contains", "json_not_contains"):
        needles = expected if isinstance(expected, list) else [expected]
        matched = _json_match(pv, needles)
        include = op == "json_contains"
        violations = [item for item, found in zip(needles, matched) if found != include]
        passed = not violations
        if violations:
            detail = "missing" if include else "matched"
            reason = f"op={op} {detail}={json.dumps(violations, ensure_ascii=False)[:240]}"
    elif op == "length_equals":
        if not isinstance(pv, (list, str, dict)):
            return ungraded("incompatible_length_operand")
        passed = len(pv) == expected
    else:
        raise ValueError(f"Unknown contract operation: {op}")

    return {"status": "pass" if passed else "fail", "reason": reason, "event": event}
