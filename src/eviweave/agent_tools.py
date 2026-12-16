"""Shared LLM tool-call helpers, base-repo tool schemas, and JSON reply parsing."""

from __future__ import annotations

import json
import posixpath
from collections.abc import Callable
from typing import Any

MAX_TOOL_LINE_CHARS = 2_000     # Per-line cap (OpenCode / Claude Code read & grep standard)
MAX_TOOL_OUTPUT_CHARS = 16_000  # Per-call cap (Anthropic str_replace_editor / OpenHands ICLR'25 / SWE-agent NeurIPS'24)


def normalize_repo_rel(path: str) -> str:
    """Normalize a repo-relative path, rejecting empty or parent-escaping inputs."""
    raw = str(path or "").strip().removeprefix("/app/").lstrip("/")
    if not raw:
        return ""
    norm = posixpath.normpath(raw)
    if norm in (".", "") or norm.startswith(".."):
        return ""
    return norm


def truncate_tool_output(
    text: str,
    *,
    max_line_chars: int = MAX_TOOL_LINE_CHARS,
    max_total_chars: int = MAX_TOOL_OUTPUT_CHARS,
) -> str:
    """Bound repository read/search tool output with explicit truncation markers."""
    if not text or (max_line_chars <= 0 and max_total_chars <= 0):
        return text
    out = text
    if max_line_chars > 0:
        clipped: list[str] = []
        changed = False
        for ln in text.splitlines():
            if len(ln) > max_line_chars:
                changed = True
                clipped.append(
                    f"{ln[:max_line_chars]} ... [line truncated: {len(ln) - max_line_chars} chars elided]"
                )
            else:
                clipped.append(ln)
        if changed:
            out = "\n".join(clipped)
    if max_total_chars > 0 and len(out) > max_total_chars:
        elided = len(out) - max_total_chars
        out = (
            f"{out[:max_total_chars]}\n"
            f"<response clipped> ({elided} chars elided; use a narrower line range or path_prefix)"
        )
    return out


BASE_READ_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_base_file",
            "description": "Read a slice of lines from a pre-patch `base` repository file (read-only, never sees candidate patch).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Repo-relative path (e.g. 'src/index.ts')."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 120, max 160 lines)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_base_repo",
            "description": "Run `git grep -n -E` on the pre-patch `base` commit to verify existing defaults, signatures, or helpers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Extended regex pattern to search for."},
                    "path_prefix": {"type": "string", "description": "Optional repo-relative directory or file prefix."},
                },
                "required": ["pattern"],
            },
        },
    },
]


def execute_base_tool_call(
    tc: dict[str, Any],
    *,
    read_base_lines: Callable[[str, int, int], str],
    search_base_repo: Callable[[str, str], str],
    lookup_blocked: bool,
    phase_gate_msg: str,
) -> tuple[str, str, dict[str, Any]]:
    """Execute one `read_base_file` or `search_base_repo` tool call with phase gating and truncation."""
    fn = tc["function"]["name"]
    meta: dict[str, Any] = {"fn": fn}
    if fn in ("read_base_file", "search_base_repo") and lookup_blocked:
        return tc["id"], phase_gate_msg, meta
    try:
        args = json.loads(tc["function"].get("arguments") or "{}")
    except json.JSONDecodeError as exc:
        return tc["id"], f"ERROR: invalid JSON arguments: {exc}", meta
    if not isinstance(args, dict):
        return tc["id"], f"ERROR: tool arguments must be a JSON object, got {type(args).__name__}", meta
    if fn == "read_base_file":
        rel = str(args.get("path") or "")
        try:
            s_ln = int(args.get("start_line") or 1)
            e_ln = int(args["end_line"]) if args.get("end_line") else (s_ln + 119)
        except (TypeError, ValueError) as exc:
            return tc["id"], f"ERROR: invalid line range: {exc}", meta
        meta["file_read"] = f"{rel}:{s_ln}-{e_ln}"
        return tc["id"], truncate_tool_output(read_base_lines(rel, s_ln, e_ln)), meta
    if fn == "search_base_repo":
        pat = str(args.get("pattern") or "")
        pfx = str(args.get("path_prefix") or "")
        meta["search"] = f"{pat}@{pfx}"
        return tc["id"], truncate_tool_output(search_base_repo(pat, pfx)), meta
    return tc["id"], f"ERROR: unknown tool {fn}", meta


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # A second decision or index must not silently override the first.
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"duplicate JSON field: {key}")
        obj[key] = value
    return obj


def _invalid_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def parse_json_reply(content: str) -> dict[str, Any]:
    """Require a complete, unambiguous JSON object exactly as submitted."""
    if not isinstance(content, str) or not content.strip():
        raise ValueError("missing JSON reply")
    parsed = json.loads(content, object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    if not isinstance(parsed, dict):
        raise ValueError(f"LLM reply is not a JSON object: {type(parsed).__name__}")  # noqa: TRY004 - invalid model output
    return parsed


def parse_terminal_reply(response: dict[str, Any], terminal_tool: str) -> dict[str, Any] | None:
    """Return the single JSON decision or None on a non-terminal lookup turn."""
    choice = response["choices"][0]
    finish = choice.get("finish_reason")
    if finish not in (None, "stop", "tool_calls"):
        raise ValueError(f"incomplete reply: finish_reason={finish}")
    message = choice["message"]
    calls = message.get("tool_calls") or []
    if not calls:
        return parse_json_reply(message.get("content"))
    if all(call["function"]["name"] != terminal_tool for call in calls):
        return None
    if len(calls) != 1:
        raise ValueError(f"{terminal_tool} must be the only tool call")
    return parse_json_reply(calls[0]["function"].get("arguments"))
