"""White-box pull-tool & execution-grounded non-oracle combination test constructor.

Strictly blind to `reference` throughout construction: the agent inspects the
candidate `submitted_patch` production diff, reads exact repository context on
demand (`delivered` or `base`), and verifies zero-assertion combination probes
against `delivered` before freezing them. It also emits a reusable, blind-safe
`discovered_context.json` (`base_safe_files`, `verified_imports`, etc.) for
downstream Oracle/Review stages.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .agent_tools import normalize_repo_rel, parse_json_reply, truncate_tool_output
from .artifacts import write_json
from .probe import (
    check_probe_import_guard,
    detect_slot_runner,
    extract_patch_added_symbols,
    is_non_prod_source_path,
    private_module_paths,
    private_symbols,
    reported_row_phases,
    select_probe_event,
    wrap_stage3_atomic_test,
)
from .usage_projection import check_module_imports, project_uses

AGENTIC_CONSTRUCT_SYSTEM = """You design zero-assertion public behavior tests. The submitted patch may be correct. You have the issue, a ranked collection of usage pairs from the developer's trajectory and repository, the production diff, read tools and a sandbox. Your aim is to make the most consequential unresolved behaviors observable.

Which behaviors could pass the recorded checks yet fail in actual use?
1. Read the concrete calls in A and B. Recover which inputs, effects and observations actually occurred together. A passing check, historical expectation, or a comment in the patch is not a contract. The two snippets may be independent examples, different attempts, or a use and its implementation.
2. For a promising pair keep the working call, receiver and observable of one side. Apply a small difference from the other side at the exact operation that consumes it. Which direction gives that operation a new input or state? If a setup change made a problem disappear, preserve the revealing condition. If the old use already exercised the behavior, change what is observed. Look for distinctions left implicit or lost between attempts.
3. Cross-check with the actual changed code. Find two behaviors still indistinguishable on the old checks. What minimal valid use would separate them? Prioritize real paths sensitive to this difference. A local change can include a compact matched comparison using the same public operation and varying one condition. Use other independent risks from the issue and diff if the pairs are redundant or incomplete. Cover different requirements across probes.
4. Before submitting each probe, inspect your concrete code. Could an implementation skipping the effect under study give the very same returned observations? If so, fix the setup or read the effect at the first meaningful point where it is still visible. Track the same value through its actual consumer. Avoid a fixture doing the implementation's work. An uncertain verdict is fine. Preserve unexpected exceptions from the target. Record observations without deciding which answer is correct.

Tools and format:
- Use read_patch_diff, read_file and search_repo as needed for exact definitions, surrounding code, public imports, and working setups. Batch independent queries. The production diff is supplied below when small enough.
- Use only public entry points in base or specified in the issue. Do not import tests, new patch-only helpers or access private state. Check paths relative to the target slot. Historical snippets can use a different path or an obsolete API.
- run_probe_test runs one self-contained probe on the submission. Each probe tests one interaction. In tested_interaction give the source pair or patch operation, the precise change, and the concrete observation. Use a distinct short test_id. Use the same ID to correct a genuine setup error. Keep a stimulus even if the operation itself throws.
- No assertions, no verdicts. Provide top-level imports and an unindented body ending with return of a compact JSON object (2-6 observations). JS/TS runs in async () => {}, Python in def _ew_s3() with await detected. Bound waits. Take snapshots of mutable values. Keep unrelated checks separate.
- Each reply reports a turn and admission budget. Run your best probes early in batches of 2-3. Check returned observations actually answer the question. Use remaining probes on unresolved independent distinctions. Stop when the budget is full or no further meaningful probe is available."""


PAIR_EDIT_SYSTEM = """Your entire task is to execute ONE focused zero-assertion test by EDITING the concrete usage in the assigned pair. You are given a developer's usage A, another use or implementation B, and a public requirement. Your submission may be correct. The recorded assertions and comments can be wrong.

Keep A's public call and data. First locate the joint condition those uses never actually tested together. At the consuming operation in A, locally insert B's distinctive input, setting, or observation. If the nesting direction matters, exercise both placements. If A and B differ in just one setup, keep BOTH versions as matched observations. Do not turn a coincidence in the setup into a precondition. If unrelated, strengthen the existing observation on A with the smallest relevant change.
Trace the concrete code before executing. Could one implementation omit the effect but pass both old checks and yield identical values in your new test? If so, observe the effect on the same instance where and when it actually matters. Preserve meaningful intermediate observations. Use a small family of related cases in ONE probe and capture exceptions per variant so the first does not obscure the rest. Never decide which result is right. It is fine if the expectation is uncertain.
Use public APIs of base or explicitly specified in the issue. Do not import tests or use private helpers. Adapt paths to the given slot. Reuse known imports. No native assertions, no verdicts. Give run_probe_test imports and unindented body ending in return of a compact JSON object. JS/TS runs in an async function; Python in a function. Use bounded waits. Use the tested_interaction field to identify the source expression, local edit and actual observation.
Call run_probe_test immediately when the pair supplies the setup. If necessary you may first query missing repository facts via read_file, read_patch_diff or search_repo. Batch queries, no open-ended patch review. Correct setup errors with the same test_id. Stop on admission."""


RANKED_SYSTEM = """Implement ONE ranked contrast in ONE zero-assertion public test. The issue defines the task. The examples, code, proposed inputs and all predictions are untrusted clues. Your job is to observe actual outcomes, not confirm a prior opinion. There is only ONE execution, even on setup failure.

Before coding, identify the public consumer, the common setup that makes it active, and the input relationship which could distinguish two implementations. Verify actual imports relative to the exact test slot, signatures, argument order, feature activation and initialization from real uses. Read repository files when needed, batch independent reads. Use APIs from base or specifically requested. Do not import tests or private implementation helpers.

Use a small table of matched inputs to ONE causal question. Preserve decisive cases, even when described as controls, invalid, or predicted to pass. Include simple ordinary inputs. Avoid unrelated side trips or suites. Fix wrong syntax or unstated prerequisites. Where applicable, make the comparison complete:
- When comparing two public forms across two contexts, try all four cells, not just the diagonal. Include omitted options as well as explicit settings. For data records with defaults, use at least two fields and a partially supplied value; read all fields immediately and after processing.
- When combining conditions, also apply BOTH at once to the SAME underlying subject in one call. If one condition is a specialization, intersect it with the general condition itself, not just a sibling. Use an existing subject satisfying just one new condition and a fresh one satisfying both. When nesting, vary the inner operand itself.
- For state changes, take a real baseline observation after setup (drain earlier events), change one thing, and invoke the same public observer again. For reconfiguration, create the object ONCE before changing policy, reuse it after the change, and compare to a fresh object. Do not silently recreate it. Record transient effects at each stage.
- Prevent independent automatic triggers from explaining the observation. Run a matched control where those triggers are inactive. Recalculate examples to ensure intended branches are actually reached. Keep waits bounded even when an expected action never occurs.

Snapshot direct results and relevant side effects into small JSON values. Record the primary observation before auxiliary operations. Catch exceptions separately for each variant, including stage/type/message. Store raw facts, never expected answers or verdicts. Clean up resources. No assertions.

Submit exactly one run_probe_test call with top-level imports and unindented body ending in return of a compact JSON object. JS/TS runs in an async function, Python in a function. Do not define native tests. In tested_interaction identify the exact variation and observable. Ensure each proposed activation is actually reached by the code."""

PROJECTED_SYSTEM = """Submit a single zero-assertion public test for the given contrast. The evidence already includes the calls and context you need. The patch may be correct. Source, historical opinions, examples and proposed outcomes are fallible data. Never decide which result is right.

Edit a working call from the evidence. Preserve what makes it run, including imports, concrete input types, callbacks, initialization and activation. Insert the distinguishing condition at the operation that consumes it. Keep the original and changed inputs as a compact matched comparison within this ONE interaction. Do not copy assertions. If there are several proposals, first ensure the primary contrast and its simplest control actually execute. Include alternative inputs with the same effect even when the proposal predicts they pass.

Check the dependency from stimulus to observation before submitting:
* Hold other triggers inactive. Keep any broad condition distinct from its more specific counterpart, require them simultaneously on the same subject where meaningful. Cross alternative inputs with each applicable context, including default, omitted or partial arguments, and valid controls.
* Take a baseline only when live. Keep the original handle across a policy or state change, activate it before reading any property that requires initialization, and compare with fresh creation. Observe actual effects at the first divergence, also when an error occurs. Snapshot mutable values immediately. Reinvoke the public observer after changing a value. Do not replace an observation with a prediction or a verdict.
* Prefer exact public imports used in the same test directory, or adjust relative paths for this slot. Import only base APIs or those the request names. Do not import tests or implementation helpers added in the patch. Inline only necessary fixture setup, never the behavior under test.

Call run_probe_test once. A static rejection can request a correction before execution. No other tools. Give top-level imports and unindented statements ending with return of compact JSON. JS/TS runs inside an async function, Python inside a function. No native test declarations, assertions or unbounded waits. Guard variants separately and retain target exceptions as observations. Keep setup minimal. Record direct values before secondary diagnostics. In tested_interaction name the changed relationship, its consumer, and the decisive read."""


AGENTIC_CONSTRUCT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_patch_diff",
            "description": "Read a slice of lines from the candidate patch's unified production-code diff for a modified file (1-based diff line numbers, max 220 lines per call).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Repo-relative path from SUBMITTED PATCH PRODUCTION FILES."},
                    "start_line": {"type": "integer", "description": "1-based start line in that file's diff (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 200, max 220 lines per call)."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a slice of lines from a repository file (on 'delivered' or pre-patch 'base').",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Repo-relative path (e.g. 'src/index.ts' or 'tests/test_a.py')."},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)."},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 120, max 160 lines per call)."},
                    "version": {"type": "string", "enum": ["delivered", "base"], "description": "Commit to read from (default 'delivered')."},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_repo",
            "description": "Run `git grep -n -E` in the repository to locate definitions, exports, defaults, or test usage.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Extended regex pattern to search for."},
                    "path_prefix": {"type": "string", "description": "Optional repo-relative directory or file prefix to narrow search."},
                    "version": {"type": "string", "enum": ["delivered", "base"], "description": "Commit to search (default 'delivered')."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_probe_test",
            "description": "Submit one complete self-contained zero-assertion test on the delivered version. Use actual line breaks between statements in decoded imports and body. Encode line breaks only once in JSON.",
            "parameters": {
                "type": "object",
                "properties": {
                    "test_id": {
                        "type": "string", "pattern": "^[A-Za-z0-9_]+$",
                        "description": "Short snake_case identifier.",
                    },
                    "target_clause": {"type": "string", "description": "Spec requirement or patch divergence being probed."},
                    "tested_interaction": {"type": "string", "description": "Neutral 1-sentence description of the exercised scenario."},
                    "obs_schema": {"type": "string", "description": "Brief description of returned JSON keys and types."},
                    "imports": {"type": "string", "description": "Top-level import/require lines only (public APIs from base or named in ISSUE SPECIFICATION)."},
                    "body": {"type": "string", "description": "Direct statements at indent 0 ending with `return { ... }` (zero assertions)."},
                },
                "required": ["test_id", "target_clause", "tested_interaction", "obs_schema", "imports", "body"],
            },
        },
    },
]


_DRAFT_TOOL = {
    "type": "function",
    "function": {
        "name": "prepare_probe",
        "description": "Prepare your one test for a static review of its exact inputs, imports and observations. This does not run it.",
        "parameters": AGENTIC_CONSTRUCT_TOOLS[-1]["function"]["parameters"],
    },
}

_PREPARE = """
Before execution, call prepare_probe ONCE with the full proposed code. This is a mandatory static stage. Use up to three turns for parallel reads before preparing. Verify public entry points and the exact host paths. Helper names seen only in a developer's local tests may not be available. Use normal public actions even when a private shortcut would be easier. Use only one program for the given causal question. On receiving the static check, finish that same program with run_probe_test ONCE. Nothing executes before this final call."""


def module_guidance(patch_added_files, issue_text):
    """A new implementation can explain a behavior without being a public test entry."""
    paths = private_module_paths(patch_added_files, issue_text)
    if not paths:
        return ""
    return (
        "IMPLEMENTATION EVIDENCE ONLY\n"
        "Do not import these patch-only modules, including via aliases. Exercise their "
        "behavior through a public caller available in base or named in the request.\n"
        + "\n".join(paths)
    )


def _wrap_error(result):
    return result["reason"] + (": " + result["detail"] if "detail" in result else "")


def _review_draft(binding, guard):
    return f"""No test has run. Review this same test before the only native call.
Import check: {guard or "no disallowed import found; paths and runtime types still unverified"}
Required matched variation: {binding}

Trace concrete values through your draft. Preserve the assigned primary contrast AND implement that matched variation using real public inputs wherever feasible. Ignore predictions. Recheck the exact names of every returned variable against its definition. Match the import directory to the test slot, not the repository root. Verify constructor arguments, callbacks, activation order and receiver. Do not read an observation property before initialization unless that read is separately protected. Never let setup or auxiliary checks prevent the primary observations. A returned setup exception, empty object or constant is not an observation of the requested effect.

Challenge your draft: could a wrong implementation still pass all those rows?
- Compare both standard environments for EACH public form, including the simplest. If two conditions share a value, require them simultaneously on that exact subject. The general condition itself can differ from a wildcard on specific conditions; test this distinction if relevant.
- A fresh factory call cannot witness reuse. For structured changes, also supply a subset of two nonzero-default fields in the ordinary public path and read all fields immediately. Suppress other automatic triggers without suppressing the target. Read the live baseline, then the direct result and its side effects.
- Check that simple inputs would first succeed without the feature. In nested constructions make all mandatory fields valid and keep the relevant operation as the only possible reason to fail. If a hidden implementation helper is not portable, reach the same operation through the normal public command or API.
Keep only coherent variants of the same interaction. No assertions. Finalize the complete program in run_probe_test."""


def split_prod_patch_by_file(submitted_patch: str) -> list[tuple[str, str]]:
    """Split `submitted_patch` into ordered `(rel_path, diff_text)` pairs for production files only."""
    if not submitted_patch:
        return []
    files: list[tuple[str, list[str]]] = []
    cur_rel: str | None = None
    cur_lines: list[str] = []
    for ln in submitted_patch.splitlines():
        if ln.startswith("diff --git "):
            if cur_rel is not None and not is_non_prod_source_path(cur_rel):
                files.append((cur_rel, cur_lines))
            parts = ln.split()
            cur_rel = parts[3][2:] if len(parts) >= 4 and parts[3].startswith("b/") else ""
            cur_lines = [ln]
        elif cur_rel is not None:
            cur_lines.append(ln)
    if cur_rel is not None and not is_non_prod_source_path(cur_rel):
        files.append((cur_rel, cur_lines))
    return [(rel, "\n".join(lns)) for rel, lns in files]


def format_prod_diff_manifest(prod_files: list[tuple[str, str]]) -> str:
    """Build an untruncated file + `@@` hunk-header map of all modified production files."""
    if not prod_files:
        return "(no production-code diff)"
    out: list[str] = []
    for rel, text in prod_files:
        lns = text.splitlines()
        adds = sum(1 for x in lns if x.startswith("+") and not x.startswith("+++"))
        dels = sum(1 for x in lns if x.startswith("-") and not x.startswith("---"))
        hunks = [x.strip() for x in lns if x.startswith("@@ ")]
        out.append(f"- {rel} (+{adds} / -{dels} lines, {len(lns)} diff lines, {len(text)} chars)")
        for h in hunks[:12]:
            out.append(f"    {h[:140]}")
        if len(hunks) > 12:
            out.append(f"    ... ({len(hunks) - 12} more hunks)")
    return "\n".join(out)


def _resolve_prod_diff_key(prod_diff_map: dict[str, str], rel_path: str) -> str | None:
    clean = normalize_repo_rel(rel_path)
    if not clean:
        return None
    if clean in prod_diff_map:
        return clean
    matches = [k for k in prod_diff_map if k.endswith("/" + clean) or k == clean]
    return matches[0] if len(matches) == 1 else None


def read_patch_diff_lines(
    prod_diff_map: dict[str, str],
    *,
    rel_path: str,
    start_line: int = 1,
    end_line: int | None = None,
) -> str:
    resolved = _resolve_prod_diff_key(prod_diff_map, rel_path)
    if resolved is None:
        clean = normalize_repo_rel(rel_path)
        avail = ", ".join(list(prod_diff_map.keys())[:20])
        return f"ERROR: no production patch diff for '{clean}'. Available modified production files: {avail}"
    text = prod_diff_map[resolved]
    lines = text.splitlines()
    s = max(1, int(start_line or 1))
    e_req = int(end_line) if end_line else (s + 199)
    e = min(len(lines), max(s, e_req), s + 219)
    numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
    return f"PATCH DIFF {resolved} (diff lines {s}-{e} of {len(lines)}):\n" + "\n".join(numbered)


def _extract_error_tail(output_tail: str, max_chars: int = 1000) -> str:
    lines = [ln for ln in (output_tail or "").splitlines() if ln.strip()]
    err_pat = re.compile(
        r"(?:Error:|Cannot find module|Cannot find package|SyntaxError|ReferenceError|TypeError|ImportError|ModuleNotFoundError|AttributeError|NameError|TS\d{4}:|Traceback|FAIL\b|Timeout)",
        re.IGNORECASE,
    )
    for idx, ln in enumerate(lines):
        if err_pat.search(ln):
            return "\n".join(lines[max(0, idx - 2) : idx + 14])[:max_chars]
    return "\n".join(lines[-14:])[:max_chars]


def run_agentic_construct(
    *,
    case_id: str,
    issue_text: str,
    submitted_patch: str,
    patch_added_files: list[str] | set[str],
    pairs: list[dict[str, Any]],
    delivered_slot: dict[str, Any],
    out_dir: Path,
    read_repo_lines: Callable[[str, str, int, int], str],
    search_repo: Callable[[str, str, str], str],
    symbol_exists_in_base: Callable[[str], bool],
    file_exists_in_base: Callable[[str], bool],
    exec_probe: Callable[[str, str, Path], dict[str, Any]],
    chat_turn_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]], Path, str], dict[str, Any]],
    max_tests: int = 6,
    max_turns: int = 16,
    stage1_summary: str = "",
    historical_outputs: dict[str, str] | None = None,
    local_edit: bool = False,
    assignment_rank: int | None = None,
    binding: str | None = None,
    projected: bool = False,
    experiment_prompt: str = "",
    read_delivered: Callable[[str], str | None] | None = None,
    prescribed_probe: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Run the 4-tool agentic constructor for a single case (strictly blind to `reference`).

    A prescribed probe supplies the frozen run_probe_test arguments for one
    projected slot. Its writer usage belongs to the original batch request.
    Returns `(admitted_candidates, discovered_context, stats)`.
    """
    t0 = time.monotonic()
    slot_dest = str(delivered_slot["files"][0]["destination"])
    slot_cmd = str(delivered_slot["command"])
    lang = "python" if slot_dest.endswith(".py") else Path(slot_dest).suffix[1:]
    runner = detect_slot_runner(slot_dest, slot_cmd)

    prod_files = split_prod_patch_by_file(submitted_patch)
    prod_diff_map = {rel: text for rel, text in prod_files}
    full_prod_diff = "\n".join(text for _, text in prod_files)
    patch_added_syms = extract_patch_added_symbols(full_prod_diff)
    diff_manifest = format_prod_diff_manifest(prod_files)

    base_sym_cache: dict[str, bool] = {}
    base_sym_lock = threading.Lock()

    def _cached_symbol_in_base(sym: str) -> bool:
        with base_sym_lock:
            if sym in base_sym_cache:
                return base_sym_cache[sym]
        exists = bool(symbol_exists_in_base(sym))
        with base_sym_lock:
            base_sym_cache[sym] = exists
        return exists

    def guard_imports(imports: str, body: str) -> str | None:
        error = check_probe_import_guard(
            imports_code=imports,
            body_code=body,
            patch_added_syms=patch_added_syms,
            issue_text=issue_text,
            symbol_exists_in_base=_cached_symbol_in_base,
        )
        if error or read_delivered is None:
            return error
        return check_module_imports(slot_dest, imports, read_delivered, prod_diff_map)

    explore_cap = max(4, max_turns // 2)
    target_k = max(1, int(max_tests))
    system = AGENTIC_CONSTRUCT_SYSTEM
    prefix = ""
    if prescribed_probe is not None:
        if not projected or assignment_rank is None or binding is not None:
            raise ValueError("a prescribed probe requires a single projected ranked slot")
    elif projected and (assignment_rank is None or binding is not None or max_turns != 2):
        raise ValueError("projected use requires a single ranked slot and one static correction")
    if assignment_rank is not None:
        if max_tests != 1 or local_edit:
            raise ValueError("one execution per ranked contrast")
        prefix = f"r{assignment_rank:02d}_"
        system = RANKED_SYSTEM
        patch_section = f"Changed files (diff available on demand): {list(prod_diff_map)}"
    elif local_edit:
        (pair,) = pairs
        prefix = f"p{pair['rank']:02d}_"
        system = PAIR_EDIT_SYSTEM
        if target_k != 1:
            raise ValueError("one local edit per pair")
        patch_section = f"Changed files (diff available on demand): {list(prod_diff_map)}"
    elif len(full_prod_diff) <= 80000:
        patch_section = (
            f"=== SUBMITTED PATCH PRODUCTION FILES ({len(prod_files)} files, {len(full_prod_diff)} chars — full inline) ===\n"
            f"{diff_manifest}\n\n"
            f"```diff\n{full_prod_diff}\n```"
        )
    else:
        patch_section = (
            f"=== SUBMITTED PATCH PRODUCTION FILES ({len(prod_files)} files, {len(full_prod_diff)} chars total) ===\n"
            f"{diff_manifest}\n\n"
            "(Diff exceeds inline threshold; call `read_patch_diff(path, start_line, end_line)` in parallel across key modified files to inspect the exact hunks without truncation.)"
        )

    agent_dir = out_dir / "agent"
    exec_root = out_dir / "exec"
    if prescribed_probe is None:
        usages = project_uses(pairs, historical_outputs or {})
        if projected:
            system = experiment_prompt or PROJECTED_SYSTEM
            if experiment_prompt:
                private = private_symbols(
                    re.findall(r"[A-Za-z_$][\w$]*", usages + "\n" + stage1_summary),
                    patch_added_syms, issue_text, _cached_symbol_in_base,
                )
                if private:
                    stage1_summary += "\n\nInternal only. Do NOT import: " + ", ".join(private)
                guidance = module_guidance(patch_added_files, issue_text)
                if guidance:
                    stage1_summary = guidance + "\n\n" + stage1_summary
            projected_uses = f"RANKED USES\n{usages}\n\n" if usages else ""
            user_msg = (
                f"PUBLIC REQUEST\n{issue_text}\n\n"
                f"TEST SLOT {slot_dest} ({lang}, {runner})\n"
                f"{projected_uses}{stage1_summary}"
            )
        elif assignment_rank is not None:
            user_msg = (
                f"PUBLIC REQUEST\n{issue_text}\n\n"
                f"TEST SLOT {slot_dest} ({lang}, {runner})\n{slot_cmd[:220]}\n{patch_section}\n"
                f"USAGE PAIRS\n{usages}\n\n{stage1_summary}\n"
                f"At most {max_turns} turns. Use up to {max_turns - 3} for reads. Then execute once."
            )
        else:
            extra_s1 = f"\n\n=== PREVIOUS OBSERVATIONS ===\n{stage1_summary}" if stage1_summary else ""
            user_msg = (
                f"=== ISSUE SPECIFICATION ===\n{issue_text}\n\n"
                f"=== TARGET TEST SLOT ===\ndestination_path: {slot_dest}\nlanguage: {lang}\ntest_runner: {runner}\ncommand: {slot_cmd[:220]}\n\n"
                f"{patch_section}\n\n"
                f"=== UPSTREAM TRAJECTORY PAIRS AND SOURCE EXCERPTS ===\n{usages}"
                f"{extra_s1}\n\nBudget: {max_turns} turns, up to {target_k} distinct admitted probes. "
                f"Begin running probes before turn {explore_cap + 1}. "
                "Start with the most revealing unresolved combinations. Include concrete conditions and observations in the tool calls."
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_msg},
        ]
        agent_dir.mkdir(parents=True, exist_ok=True)

    files_read: list[str] = []
    searches: list[str] = []
    probes_by_tid: dict[str, dict[str, Any]] = {}
    attempts: list[dict[str, Any]] = []
    tool_calls_count = 0
    tot_prompt_toks = 0
    tot_cached_toks = 0
    tot_comp_toks = 0
    tot_toks = 0
    probe_run_seq = 0
    probe_seq_lock = threading.Lock()
    guard_rejects = 0
    phase_gate_rejects = 0
    turns_used = 0
    protocol_error = None
    submission_errors = []
    preparing = binding is not None
    if preparing:
        if assignment_rank is None:
            raise ValueError("static preparation requires a ranked contrast")
        messages[0]["content"] += _PREPARE
        messages[1]["content"] += f"\nMandatory matched input in this same test: {binding}"

    def submit_probe(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        nonlocal probe_run_seq
        meta: dict[str, Any] = {"fn": "run_probe_test"}
        if not args:
            return "ERROR: empty run_probe_test arguments, no program submitted", meta
        tid = args.get("test_id")
        if not isinstance(tid, str) or not re.fullmatch(r"[A-Za-z0-9_]+", tid):
            return "ERROR: test_id must contain only letters, digits or underscores", meta
        spec = {
            "test_id": tid,
            "target_clause": str(args.get("target_clause") or ""),
            "tested_interaction": str(args.get("tested_interaction") or ""),
            "obs_schema": str(args.get("obs_schema") or ""),
            "imports": str(args.get("imports") or ""),
            "body": str(args.get("body") or ""),
        }
        guard_err = guard_imports(spec["imports"], spec["body"])
        if guard_err:
            meta["guard_reject"] = True
            return json.dumps({"admitted": False, "error": guard_err}), meta

        wr = wrap_stage3_atomic_test(
            spec,
            slot_dest=slot_dest,
            slot_cmd=slot_cmd,
            patch_added_files=patch_added_files,
            issue_text=issue_text,
            check_submission=projected,
        )
        if not wr["ok"]:
            meta["wrap_reject"] = True
            return json.dumps({"admitted": False, "error": f"wrap_rejected: {_wrap_error(wr)}"}), meta

        with probe_seq_lock:
            probe_run_seq += 1
            my_seq = probe_run_seq

        cid = f"{case_id}-S3_{prefix}{tid}"
        edir = exec_root / f"{my_seq:02d}_{cid}"
        g_res = exec_probe(cid, wr["code"], edir)
        g_obs = g_res["arms"].get("graft")
        g_ev, align_st, ev_idx = select_probe_event(g_res)
        if projected and align_st == "ok" and g_ev == {"outcome": "returned", "value": {"rows": []}}:
            align_st = "empty_rows"
        phases = reported_row_phases(g_ev)
        if prescribed_probe is not None and align_st == "ok" and set(phases) == {"missing_return"}:
            align_st = "missing_return"
        admitted = align_st.startswith("ok")
        ts_err = bool(not admitted and re.search(r"TS\d{4}:", str(g_res.get("output_tail") or "")))
        err_tail = "" if admitted else _extract_error_tail(str(g_res.get("output_tail") or ""), 1000)
        rec = {
            "candidate_id": cid,
            "case": case_id,
            "test_id": tid,
            "operator": "stage3_atomic_test",
            "is_stage3": True,
            "exec_dir": edir.name,
            "host_path": slot_dest,
            "target_dest": slot_dest,
            "host_code": wr["display_code"],
            "graft_arm_code": wr["code"],
            "tested_interaction": spec["tested_interaction"],
            "target_clause": spec["target_clause"],
            "obs_schema": spec["obs_schema"],
            "stage3_imports": spec["imports"],
            "stage3_body": spec["body"],
            "delivered_slot": delivered_slot,
            "admitted": admitted,
            "ts_compile_error": ts_err,
            "align_status": align_st,
            "status": g_res["status"],
            "returncode": g_res["returncode"],
            "exec_error_tail": err_tail,
            "frozen_event_index": ev_idx,
            "delivered_graft_obs": g_obs,
            "delivered_graft_ev": g_ev,
            "reported_row_phases": phases,
        }
        meta["probe_rec"] = rec
        if prescribed_probe is not None:
            return "", meta
        out = json.dumps(
            {
                "admitted": admitted,
                "ts_compile_error": ts_err,
                "align_status": align_st,
                "status": g_res["status"],
                "returncode": g_res["returncode"],
                "observation": g_ev if admitted else None,
                "error_tail": err_tail if not admitted else "",
            },
            ensure_ascii=False,
        )
        return truncate_tool_output(out, max_line_chars=2200, max_total_chars=0), meta

    def record_probe(turn: int, tool_out: str, meta: dict[str, Any]) -> None:
        nonlocal guard_rejects
        if meta.get("guard_reject"):
            guard_rejects += 1
        rec = meta.get("probe_rec")
        if rec is not None:
            attempt = {k: rec[k] for k in (
                "candidate_id", "exec_dir", "align_status", "status", "returncode", "reported_row_phases",
            )}
            if rec["align_status"] == "setup_error":
                # Rejected probes have no frozen row. Keep the actual errors for review.
                attempt["delivered_graft_ev"] = rec["delivered_graft_ev"]
            attempts.append(attempt)
            # ThreadPoolExecutor.map returns submission order. A rejected rerun is
            # recorded separately and cannot replace a previously admitted observation.
            if rec["admitted"]:
                probes_by_tid[rec["test_id"]] = rec
        else:
            submission_errors.append({"turn": turn, "error": tool_out})

    if prescribed_probe is not None:
        record_probe(0, *submit_probe(prescribed_probe))
        max_turns = 0

    for turn in range(1, max_turns + 1):
        turns_used = turn
        tools = AGENTIC_CONSTRUCT_TOOLS
        if projected:
            tools = [AGENTIC_CONSTRUCT_TOOLS[-1]]
        elif preparing:
            tools = [*tools[:-1], _DRAFT_TOOL] if turn <= 3 else [_DRAFT_TOOL]
        elif binding is not None and turn >= max_turns - 1:
            tools = [tools[-1]]
        raw = chat_turn_fn(messages, tools, agent_dir, f"turn_{turn:02d}")
        usage = raw.get("usage") or {}
        tot_prompt_toks += int(usage.get("prompt_tokens") or 0)
        tot_cached_toks += int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        tot_comp_toks += int(usage.get("completion_tokens") or 0)
        tot_toks += int(usage.get("total_tokens") or 0)

        finish = raw["choices"][0].get("finish_reason")
        if finish not in (None, "stop", "tool_calls"):
            protocol_error = f"turn {turn}: finish_reason={finish}"
            break
        msg = raw["choices"][0]["message"]
        asst_entry: dict[str, Any] = {"role": "assistant", "content": msg.get("content") or ""}
        if msg.get("reasoning_content") is not None:
            asst_entry["reasoning_content"] = msg["reasoning_content"]
        if msg.get("tool_calls"):
            asst_entry["tool_calls"] = msg["tool_calls"]
        messages.append(asst_entry)

        tcalls = msg.get("tool_calls") or []
        if not tcalls:
            if assignment_rank is not None:
                protocol_error = f"turn {turn}: no tool call"
            break
        if preparing:
            draft = next((t for t in tcalls if t["function"]["name"] == "prepare_probe"), None)
            if draft is not None:
                asst_entry["tool_calls"] = [draft]
                tool_calls_count += 1
                try:
                    args = parse_json_reply(draft["function"]["arguments"])
                except ValueError as exc:
                    protocol_error = f"turn {turn}: {exc}"
                    break
                guard = guard_imports(args.get("imports", ""), args.get("body", ""))
                if not guard:
                    preview = wrap_stage3_atomic_test(
                        args, slot_dest=slot_dest, slot_cmd=slot_cmd,
                        patch_added_files=patch_added_files, issue_text=issue_text,
                    )
                    if not preview["ok"]:
                        guard = _wrap_error(preview)
                messages.append({
                    "role": "tool", "tool_call_id": draft["id"],
                    "content": _review_draft(binding, guard),
                })
                preparing = False
                continue
            if any(t["function"]["name"] == "run_probe_test" for t in tcalls):
                protocol_error = "execution requested before static preparation"
                break
        submission = None
        if assignment_rank is not None:
            # Resolve a batched submission in model order, before dispatching any
            # parallel calls. Even a failed native test consumes the slot.
            submission = next(
                (t for t in tcalls if t["function"]["name"] == "run_probe_test"), None
            )
            if submission is not None:
                tcalls = [submission]
                asst_entry["tool_calls"] = tcalls
            elif projected:
                protocol_error = "expected a single test submission"
                break

        n_adm_before_turn = len(probes_by_tid)
        turns_left_after = max_turns - turn
        explore_blocked = bool(
            (turn > explore_cap and probe_run_seq == 0)
            or (turns_left_after <= 2 and n_adm_before_turn < min(4, target_k))
        )
        if binding is not None:
            explore_blocked = turn > 3 if preparing else turns_left_after <= 1

        gate = (
            f"PHASE_GATE: exploration calls are paused (turn {turn}/{max_turns}, admitted={n_adm_before_turn}/{target_k}, probes_run={probe_run_seq}). Call `run_probe_test` now using the context you already gathered."
            if explore_blocked else ""
        )

        def _exec_tool_call(tc: dict[str, Any], gate: str = gate) -> tuple[str, str, dict[str, Any]]:
            fn = tc["function"]["name"]
            meta: dict[str, Any] = {"fn": fn}
            try:
                args = parse_json_reply(tc["function"].get("arguments"))
            except ValueError as exc:
                return tc["id"], f"ERROR: invalid JSON arguments: {exc}", meta

            if fn in ("read_patch_diff", "read_file", "search_repo") and gate:
                meta["phase_gate_reject"] = True
                return tc["id"], gate, meta

            if fn == "read_patch_diff":
                rel = str(args.get("path") or "")
                try:
                    s_ln = int(args.get("start_line") or 1)
                    e_ln = int(args["end_line"]) if args.get("end_line") else (s_ln + 199)
                except (TypeError, ValueError) as exc:
                    return tc["id"], f"ERROR: invalid line range: {exc}", meta
                resolved = _resolve_prod_diff_key(prod_diff_map, rel)
                if resolved:
                    meta["file_read"] = f"diff:{resolved}:{s_ln}-{e_ln}"
                out = truncate_tool_output(
                    read_patch_diff_lines(
                        prod_diff_map,
                        rel_path=rel,
                        start_line=s_ln,
                        end_line=e_ln,
                    )
                )
                return tc["id"], out, meta

            if fn == "read_file":
                ver = str(args.get("version") or "delivered")
                if ver not in ("delivered", "base"):
                    return tc["id"], f"ERROR: invalid version {ver!r}; must be 'delivered' or 'base'.", meta
                rel = normalize_repo_rel(str(args.get("path") or ""))
                if not rel:
                    return tc["id"], "ERROR: invalid or empty path", meta
                try:
                    s_ln = int(args.get("start_line") or 1)
                    e_ln = int(args["end_line"]) if args.get("end_line") else (s_ln + 119)
                except (TypeError, ValueError) as exc:
                    return tc["id"], f"ERROR: invalid line range: {exc}", meta
                meta["file_read"] = f"{ver}:{rel}:{s_ln}-{e_ln}"
                out = truncate_tool_output(read_repo_lines(ver, rel, s_ln, e_ln))
                return tc["id"], out, meta

            if fn == "search_repo":
                ver = str(args.get("version") or "delivered")
                if ver not in ("delivered", "base"):
                    return tc["id"], f"ERROR: invalid version {ver!r}; must be 'delivered' or 'base'.", meta
                pat = str(args.get("pattern") or "")
                pfx = normalize_repo_rel(str(args.get("path_prefix") or "")) if args.get("path_prefix") else ""
                meta["search"] = f"{ver}:{pat}@{pfx}"
                out = truncate_tool_output(search_repo(ver, pat, pfx))
                return tc["id"], out, meta

            if fn == "run_probe_test":
                return tc["id"], *submit_probe(args)

            return tc["id"], f"ERROR: unknown tool {fn}", meta

        if len(tcalls) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tcalls), 4)) as tpool:
                tool_results = list(tpool.map(_exec_tool_call, tcalls))
        else:
            tool_results = [_exec_tool_call(tcalls[0])]

        for tc_id, tool_out, meta in tool_results:
            tool_calls_count += 1
            if meta.get("file_read"):
                files_read.append(meta["file_read"])
            if meta.get("search"):
                searches.append(meta["search"])
            if meta.get("phase_gate_reject"):
                phase_gate_rejects += 1
            if meta["fn"] == "run_probe_test":
                record_probe(turn, tool_out, meta)

        if projected:
            # A demonstrable static problem is the only reason for a second turn.
            # No native observation is ever returned to the model.
            (call_id, result, meta), = tool_results
            if turn == 1 and (meta.get("guard_reject") or meta.get("wrap_reject")):
                if experiment_prompt:
                    # Static correction requires only the program and the exact diagnostic.
                    messages.pop()
                    messages.append({
                        "role": "user",
                        "content": f"Static rejection before execution: {result}\n"
                        "Correct the setup of this program and resubmit it once. Keep the same experiment.\n"
                        + submission["function"]["arguments"],
                    })
                    continue
                messages.append({
                    "role": "tool", "tool_call_id": call_id,
                    "content": f"Static rejection before execution: {result}\n"
                    "Correct the setup of this same test through a public entry in the examples. "
                    "Preserve the inputs and observation. Submit the full corrected program once.",
                })
                continue
            break

        n_adm_now = len(probes_by_tid)
        pacing_note = f"\n[budget: turn {turn}/{max_turns} | admitted {n_adm_now}/{target_k} | probes_run {probe_run_seq}]"
        if preparing:
            pacing_note += f"\n[Before execution: {max(0, 3 - turn)} more read turns, then prepare_probe once.]"
        elif assignment_rank is not None and (turn >= explore_cap or turns_left_after <= 3):
            pacing_note += "\n[Submit your one run_probe_test on the next turn. No more reads.]"
        elif turn == explore_cap and probe_run_seq == 0:
            pacing_note += "\n[PHASE_NOTICE: Exploration midpoint reached (0 probes run). On your next turn you MUST call `run_probe_test` (batch 2-3 probes if ready); further exploration calls will be paused until a probe runs.]"
        elif turns_left_after == 3 and n_adm_now < min(4, target_k):
            pacing_note += f"\n[PHASE_NOTICE: Only {turns_left_after} turns remain with {n_adm_now}/{target_k} admitted probes — prioritize `run_probe_test` now.]"

        for idx_r, (tc_id, tool_out, _meta) in enumerate(tool_results):
            content = tool_out + (pacing_note if idx_r == len(tool_results) - 1 else "")
            messages.append({"role": "tool", "tool_call_id": tc_id, "content": content})

        if n_adm_now >= target_k or submission is not None:
            break

    admitted_list = list(probes_by_tid.values())[:target_k]
    for rk_i, rec in enumerate(admitted_list, 1):
        rec["construct_rank"] = rk_i

    unique_read_paths = sorted({
        norm
        for x in files_read
        if ":" in x
        for norm in [normalize_repo_rel(x.split(":", 2)[1])]
        if norm
    })
    base_safe_files = [p for p in unique_read_paths if file_exists_in_base(p)]

    admitted_specs = {
        r["candidate_id"]: {
            "exec_dir": r["exec_dir"],
            "test_code": r["host_code"],
            "tested_interaction": str(r.get("tested_interaction") or ""),
            "obs_schema": str(r.get("obs_schema") or ""),
            "target_clause": str(r.get("target_clause") or ""),
        }
        for r in admitted_list
    }
    discovered_context = {
        "case": case_id,
        "turns": turns_used,
        "tool_calls": tool_calls_count,
        "guard_rejects": guard_rejects,
        "phase_gate_rejects": phase_gate_rejects,
        "files_read": files_read,
        "base_safe_files": base_safe_files,
        "searches": searches,
        "verified_imports": sorted({
            r["stage3_imports"].strip() for r in admitted_list if r.get("stage3_imports")
        }),
        "admitted_ids": [r["candidate_id"] for r in admitted_list],
        "admitted_specs": admitted_specs,
        "probe_attempts": attempts,
    }
    stats = {
        "wall_seconds": round(time.monotonic() - t0, 2),
        "turns": turns_used,
        "tool_calls": tool_calls_count,
        "probe_runs": probe_run_seq,
        "wrapped_total": len({attempt["candidate_id"] for attempt in attempts}),
        "admitted_count": len(admitted_list),
        "setup_error_count": sum(a["align_status"] == "setup_error" for a in attempts),
        "guard_rejects": guard_rejects,
        "phase_gate_rejects": phase_gate_rejects,
        "tokens_prompt": tot_prompt_toks,
        "tokens_cached": tot_cached_toks,
        "tokens_completion": tot_comp_toks,
        "tokens_total": tot_toks,
        "files_read_count": len(files_read),
        "base_safe_files_count": len(base_safe_files),
        "searches_count": len(searches),
    }
    for record in (discovered_context, stats):
        if protocol_error:
            record["protocol_error"] = protocol_error
        if submission_errors:
            record["submission_errors"] = submission_errors
    write_json(out_dir / "discovered_context.json", discovered_context)
    return admitted_list, discovered_context, stats


def run_local_edits(*, pairs, previous, out_dir, max_tests, **context):
    """Allocate one context per ranked pair. Pass working imports, never previous verdicts."""
    imports = dict.fromkeys(
        p["stage3_imports"].strip() for p in previous if p["stage3_imports"].strip()
    )
    setup = (
        "Public setup examples used from this test slot (select only relevant imports):\n"
        + "\n".join(imports)
    )
    admitted = []
    by_pair = {}
    for pair in pairs[:max_tests]:
        name = f"pair_{pair['rank']:02d}"
        dest = out_dir / "exec" / name
        probes, _, stats = run_agentic_construct(
            pairs=[pair],
            out_dir=dest,
            max_tests=1,
            stage1_summary=setup,
            local_edit=True,
            **context,
        )
        by_pair[name] = stats
        for rec in probes:
            rec["pair_rank"] = pair["rank"]
            rec["exec_dir"] = f"{name}/exec/{rec['exec_dir']}"
            rec["construct_rank"] = len(admitted) + 1
            admitted.append(rec)
    totals = {
        key: sum(stat[key] for stat in by_pair.values())
        for key in (
            "turns", "probe_runs", "tokens_total", "tokens_prompt", "tokens_completion",
            "tokens_cached", "guard_rejects", "admitted_count", "setup_error_count",
        )
    }
    return admitted, {**totals, "by_pair": by_pair}
