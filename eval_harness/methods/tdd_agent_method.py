"""Official Dual-Track TDD-Agent (EMNLP 2026) runner for eval_harness.

Follows TDD-Agent's Test-First + Dual-Track Iterative Refinement paradigm from a
clean workspace (base_commit on DeepSWE; leak-free empty workspace on NL2Repo-Bench):
  1. Explore repository with `list_files`, `read_files`, `search_command`, `inspect_structure`.
  2. Write and submit pytest tests FIRST (`submit_tests`) BEFORE any code edits.
  3. Implement the specification in its own temporary workspace (`write_code_file` /
     `replace_in_code_file`, multi-file generalization of RepoEval's `submit_implementation`).
  4. Iteratively co-refine BOTH tests and implementation via `run_tests` using TDD-Agent's
     verbatim `execution_success_template` / `execution_failure_template` / `execution_limit`.
  5. Evaluate the final generated `test_by_agent.py` against `c_sub` (and `c_gold` when available).
"""

from __future__ import annotations

import ast
import json
import os
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from eval_harness.docker_env import (
    DockerContainer,
    evaluate_pytest_files_on_gold,
    open_patched_container,
    run_generated_pytest,
)
from eval_harness.llm_client import LLMClient, get_shared_openai_client
from eval_harness.pytest_evidence import PytestRun
from eval_harness.schema import (
    ChannelSpec,
    EndpointSpec,
    GoldEvalResult,
    MethodResult,
    ModelSpec,
    TaskInstance,
    TokenUsage,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TDD_AGENT_SRC = REPO_ROOT / "vendor/baselines/tdd_agent/repo/src"
_TDD_IMPORT_LOCK = threading.Lock()


def _load_tdd_vendor() -> tuple[list[dict[str, Any]], Any, Any, Any]:
    if not TDD_AGENT_SRC.is_dir():
        raise FileNotFoundError(
            f"Missing vendor TDD-Agent at '{TDD_AGENT_SRC}'. "
            "Clone https://github.com/Natt1e/TDD-Agent into vendor/baselines/tdd_agent/repo."
        )
    with _TDD_IMPORT_LOCK:
        os.environ.setdefault("MSWEA_GLOBAL_CONFIG_DIR", "/tmp/mswea_config")
        src_str = str(TDD_AGENT_SRC)
        if src_str not in sys.path:
            sys.path.insert(0, src_str)
        from minisweagent.models.utils.actions_tdd_toolcall import (
            TDD_TOOLS,
            _compile_list_files,
            _compile_read_files,
            _compile_search_command,
        )
        return TDD_TOOLS, _compile_list_files, _compile_read_files, _compile_search_command


# Verbatim reflection templates from vendor/baselines/tdd_agent/repo/src/minisweagent/config/repo_eval/tdd_agent.yaml
_EXEC_SUCCESS_TEMPLATE = """Your last execution was successful.
Now Reflect on :
  - whether the tests you wrote are sufficiently comprehensive and whether they cover all expected behaviors of the requested feature.
  - whether your implementation has any remaining issues and whether it fully realizes the expected behavior of the specification.
Only when you are completely confident about your implementation and tests, should you call `finish` to end your task.

Note:
  1. `run_tests` ONLY executes your latest submitted implementation and test cases (`{test_rel}`).
  2. Running the project's pre-existing test suite is not allowed. Do not attempt to use `run_tests` to execute the repository's native test suite.
  3. Before you call `run_tests` again, please ensure that you have updated at least one of tests or implementation.
  4. Rerunning `run_tests` without any new changes is meaningless and will only yield identical results.
  5. Do not resubmit identical code before calling `finish`."""

_EXEC_FAILURE_MSG = """Your last execution failed.
Carefully analyze the reasons for failure:
  - Is the implementation incorrect or incomplete?
  - Are the tests you wrote insufficient or incorrect?
Continue calling tools to refine your implementation and tests, submit and validate with `run_tests`."""

_EXEC_LIMIT_MSG = """You have exceeded the execution limit.
Now please submit your final state through the `finish` tool immediately, regardless of whether you are fully confident about your implementation and tests or not."""

_SYSTEM_PROMPT_EXISTING = """You're a software engineer working inside an existing Python codebase rooted at {workdir}.
Your task is to follow Test-Driven Development (TDD): write pytest test cases FIRST based on the specification, and then implement the requested feature in the codebase, iteratively refining BOTH your tests and your implementation via execution feedback.

You can use these tools:
1. read_files
2. search_command
3. inspect_structure
4. list_files
5. submit_tests
6. write_code_file
7. replace_in_code_file
8. run_tests
9. finish

Each of your responses SHOULD include reasoning text explaining what you're doing.
Each of your responses MUST include AT LEAST ONE tool call.
"""

_SYSTEM_PROMPT_FROM_SCRATCH = """You're a software engineer building a Python package from scratch inside {workdir}.
Your task is to follow Test-Driven Development (TDD): write pytest test cases FIRST based on the repository specification, and then implement the Python package in {workdir}, iteratively refining BOTH your tests and your implementation via execution feedback.

You can use these tools:
1. read_files
2. search_command
3. inspect_structure
4. list_files
5. submit_tests
6. write_code_file
7. replace_in_code_file
8. run_tests
9. finish

Each of your responses SHOULD include reasoning text explaining what you're doing.
Each of your responses MUST include AT LEAST ONE tool call.
"""

_INSTANCE_PROMPT_EXISTING = """# Task Instructions

## Workflow (Official TDD-Agent Dual-Track Loop)

1. Inspect the codebase structure and related files with `inspect_structure`, `read_files`, `search_command`, and `list_files`.

2. Create pytest test cases for the requested feature BEFORE editing any production code, and submit them with `submit_tests`.
   - Your submitted tests will be saved as `{test_rel}`.
   - They will be executed from `{workdir}` with `python3 -m pytest -q --no-header --tb=short --disable-warnings {test_rel}`.
   - You MUST call `submit_tests` at least once before editing any production code file.

3. Implement the requested feature across the necessary repository files using `write_code_file` (create/overwrite a file) and `replace_in_code_file` (exact search-and-replace inside a file).
   - Do NOT edit `{test_rel}` via code tools; always update tests via `submit_tests`.

4. After submitting your tests and implementing the feature, validate with `run_tests`.
   - Calling `run_tests` will execute your latest submitted `{test_rel}` against your latest implementation.

5. Iteratively analyze the execution results, refine BOTH your tests and your implementation, re-submit, and re-run with `run_tests`.

6. Only when you are completely confident about both your tests and your implementation should you finish your task with `finish`.

## Specification
{spec}
"""

_INSTANCE_PROMPT_FROM_SCRATCH = """# Task Instructions

## Workflow (Official TDD-Agent Dual-Track Loop — From-Scratch Repository)

1. Inspect `{workdir}` (e.g., `pyproject.toml`, directory layout) with `list_files` and `read_files`.

2. Create comprehensive pytest test cases covering the documented public API and behaviors BEFORE writing any library source code, and submit them with `submit_tests`.
   - Your submitted tests will be saved as `{test_rel}`.
   - They will be executed from `{workdir}` with `PYTHONPATH={workdir}:{workdir}/src python3 -m pytest -q --no-header --tb=short --disable-warnings {test_rel}`.
   - You MUST call `submit_tests` at least once before creating any library source file.

3. Implement the Python package in `{workdir}` according to the specification and `pyproject.toml` layout using `write_code_file` and `replace_in_code_file`.
   - Do NOT edit `{test_rel}` via code tools; always update tests via `submit_tests`.

4. After submitting your tests and implementing the package, validate with `run_tests`.

5. Iteratively analyze execution results, refine BOTH your tests and your implementation, re-submit, and re-run with `run_tests`.

6. Only when you are completely confident about both your tests and your implementation should you finish your task with `finish`.

## Repository Specification
{spec}
"""


def _build_tools(tdd_tools: list[dict[str, Any]], workdir: str, is_from_scratch: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (responses_api_tools, chat_api_tools) adapted to `workdir`."""
    resp_tools: list[dict[str, Any]] = []
    chat_tools: list[dict[str, Any]] = []
    example_path = "src/pkg/__init__.py" if is_from_scratch else "pkg/module.py"
    code_tools = [
        {
            "name": "write_code_file",
            "description": f"Create or overwrite a production source file in {workdir} (only allowed after initial submit_tests).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": f"Relative path from {workdir} (e.g., '{example_path}')."},
                    "content": {"type": "string", "description": "Complete file contents."},
                },
                "required": ["file_path", "content"],
            },
        },
        {
            "name": "replace_in_code_file",
            "description": f"Replace an exact unique string inside an existing production source file in {workdir} (only allowed after initial submit_tests).",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "description": f"Relative path from {workdir}."},
                    "old_str": {"type": "string", "description": "Exact existing snippet to replace (must match once)."},
                    "new_str": {"type": "string", "description": "Replacement snippet."},
                },
                "required": ["file_path", "old_str", "new_str"],
            },
        },
    ]

    for t in tdd_tools:
        fn = t["function"]
        name = fn["name"]
        if name == "submit_implementation":
            continue
        desc = fn.get("description", "").replace("/testbed", workdir)
        params = json.loads(json.dumps(fn.get("parameters", {"type": "object", "properties": {}})).replace("/testbed", workdir))
        resp_tools.append({"type": "function", "name": name, "description": desc, "parameters": params})
        chat_tools.append({"type": "function", "function": {"name": name, "description": desc, "parameters": params}})

    for ct in code_tools:
        resp_tools.append({"type": "function", **ct})
        chat_tools.append({"type": "function", "function": ct})

    return resp_tools, chat_tools


def _truncate_obs(returncode: int, output: str) -> str:
    if len(output) < 10000:
        return f"<returncode>{returncode}</returncode>\n<output>\n{output}\n</output>"
    elided = len(output) - 10000
    return (
        f"<returncode>{returncode}</returncode>\n"
        "<warning>Output too long; truncated.</warning>\n"
        f"<output_head>\n{output[:5000]}\n</output_head>\n"
        f"<elided_chars>{elided} characters elided</elided_chars>\n"
        f"<output_tail>\n{output[-5000:]}\n</output_tail>"
    )


def _inspect_structure_in_container(container: DockerContainer, file_path: str) -> str:
    p = container.exec(shlex.join(["cat", file_path]), timeout=30)
    if p.returncode != 0:
        return f"Error reading {file_path}: {p.stdout}"
    content = p.stdout
    try:
        tree = ast.parse(content)
    except SyntaxError as err:
        return f"SyntaxError while parsing: {err}"
    lines = content.splitlines()
    structure: list[tuple[int, str]] = []

    def get_decl(node: ast.AST) -> tuple[int, str]:
        start_idx = node.lineno - 1
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            for i in range(start_idx, len(lines)):
                stripped = lines[i].lstrip()
                if stripped.startswith(("class ", "def ", "async def ")):
                    return i + 1, lines[i].rstrip()
        return node.lineno, lines[start_idx].rstrip()

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            structure.append(get_decl(node))
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    structure.append(get_decl(sub))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Assign, ast.AnnAssign, ast.AugAssign)):
            structure.append(get_decl(node))
    structure.sort(key=lambda x: x[0])
    if not structure:
        return "No classes, functions, or global variables found."
    return "\n".join(f"{ln}\t{txt}" for ln, txt in structure)


def _step_llm(
    llm: LLMClient,
    items_or_messages: list[dict[str, Any]],
    resp_tools: list[dict[str, Any]],
    chat_tools: list[dict[str, Any]],
) -> tuple[str, list[tuple[str, str, str]], str, str | None]:
    """Execute one tool-calling LLM turn via `llm.pool.execute` (handles concurrency, retries, balance halt).

    Returns (api_type, [(call_id, name, arguments_json), ...], assistant_text, reasoning_content).
    """
    def _call(ep: EndpointSpec) -> tuple[str, list[tuple[str, str, str]], str, str | None]:
        oa_client = get_shared_openai_client(ep.channel)
        if ep.api_type == "responses":
            resp = oa_client.responses.create(
                model=ep.model_id,
                input=items_or_messages,
                tools=resp_tools,
            )
            llm._record_responses_usage(resp)
            fn_calls: list[tuple[str, str, str]] = []
            text_parts: list[str] = []
            for out_item in getattr(resp, "output", []) or []:
                otype = getattr(out_item, "type", "")
                if otype == "function_call":
                    fn_calls.append((out_item.call_id, out_item.name, out_item.arguments or "{}"))
                elif otype == "message":
                    for part in getattr(out_item, "content", []) or []:
                        if getattr(part, "type", "") == "output_text":
                            t = getattr(part, "text", "")
                            if t:
                                text_parts.append(t)
            return "responses", fn_calls, "\n".join(text_parts), None

        # Chat completions function-calling (supports DeepSeek thinking `reasoning_content`)
        resp = oa_client.chat.completions.create(
            model=ep.model_id,
            messages=items_or_messages,
            tools=chat_tools,
            tool_choice="auto",
        )
        llm._record_chat_usage(getattr(resp, "usage", None))
        msg = resp.choices[0].message
        text = msg.content or ""
        reasoning_content = getattr(msg, "reasoning_content", None)
        fn_calls = []
        for tc in getattr(msg, "tool_calls", None) or []:
            fn_calls.append((tc.id, tc.function.name, tc.function.arguments or "{}"))
        return "chat", fn_calls, text, reasoning_content

    return llm.pool.execute(
        llm.endpoints,
        _call,
        max_attempts=llm.channel.max_retries,
        model_name=llm.model.name,
        usage_fn=lambda: (llm.usage_snapshot(), llm.cost_usd()),
    )


def _normalize_rel_path(raw_path: str, workdir: str) -> str:
    wd_name = workdir.strip("/")
    rel = raw_path.strip()
    if rel.startswith(workdir.rstrip("/") + "/"):
        rel = rel[len(workdir.rstrip("/") + "/"):]
    rel = rel.lstrip("/")
    if wd_name and rel.startswith(wd_name + "/"):
        rel = rel[len(wd_name + "/"):]
    return rel


def run_tdd_agent(
    instance: TaskInstance,
    model: ModelSpec,
    channel: ChannelSpec,
    cfg: dict[str, Any],
    out_dir: Path,
) -> MethodResult:
    """Run official Dual-Track TDD-Agent (EMNLP 2026) and evaluate on `c_sub` (and `c_gold`)."""
    t0 = time.time()
    out_dir.mkdir(parents=True, exist_ok=True)

    step_limit = int(cfg.get("step_limit", 60))
    execution_limit = int(cfg.get("execution_limit", 10))
    wall_time_limit_s = float(cfg.get("wall_time_limit_s", 900))
    cmd_timeout_s = int(cfg.get("cmd_timeout_s", 120))
    pytest_timeout_s = int(cfg.get("pytest_timeout_s", 120))
    max_spec_chars = int(cfg.get("max_spec_chars", 48000))

    tdd_tools, compile_list_files, compile_read_files, compile_search_command = _load_tdd_vendor()
    is_from_scratch = instance.workspace_tar_path is not None
    workdir = instance.workdir
    test_rel = "tdd_agent_tests/test_by_agent.py" if is_from_scratch else "tests/test_by_agent.py"
    pythonpath = f"{workdir}:{workdir}/src" if is_from_scratch else workdir

    spec_text = instance.instruction_path.read_text(encoding="utf-8", errors="replace")
    if len(spec_text) > max_spec_chars:
        spec_text = spec_text[:max_spec_chars] + "\n...[specification truncated]..."

    sys_prompt = (_SYSTEM_PROMPT_FROM_SCRATCH if is_from_scratch else _SYSTEM_PROMPT_EXISTING).format(workdir=workdir)
    inst_prompt = (_INSTANCE_PROMPT_FROM_SCRATCH if is_from_scratch else _INSTANCE_PROMPT_EXISTING).format(
        workdir=workdir,
        test_rel=test_rel,
        spec=spec_text,
    )
    exec_success_msg = _EXEC_SUCCESS_TEMPLATE.format(test_rel=test_rel)
    resp_tools, chat_tools = _build_tools(tdd_tools, workdir, is_from_scratch)

    llm = LLMClient(model, channel)
    history: list[dict[str, Any]] = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": inst_prompt},
    ]

    trace: list[dict[str, Any]] = []
    submitted_tests = ""
    submitted_versions: list[str] = []
    code_edits_count = 0
    n_executions = 0
    n_steps = 0
    exit_reason = "step_limit"
    status = "ok"
    reason = ""

    # Phase 1: Official Dual-Track TDD-Agent inside clean container (zero c_sub visibility, zero test leakage)
    with DockerContainer(instance.image, workdir=workdir) as c_work:
        if is_from_scratch:
            # Remove hidden official NL2Repo test directories BEFORE the agent starts.
            for tf in instance.test_files:
                c_work.exec(f"rm -rf {shlex.quote(workdir + '/' + tf)}")

        dest_test = f"{workdir}/{test_rel}"
        for step in range(1, step_limit + 1):
            if time.time() - t0 >= wall_time_limit_s:
                exit_reason = "wall_time_limit"
                break
            n_steps = step

            api_used, fn_calls, assistant_text, reasoning_content = _step_llm(llm, history, resp_tools, chat_tools)

            if api_used == "responses":
                if assistant_text:
                    history.append({"role": "assistant", "content": assistant_text})
                for cid, name, raw_args in fn_calls:
                    history.append({
                        "type": "function_call",
                        "call_id": cid,
                        "name": name,
                        "arguments": raw_args,
                    })
            else:
                msg_entry: dict[str, Any] = {
                    "role": "assistant",
                    "content": assistant_text if assistant_text else (None if fn_calls else "(empty response)"),
                }
                if reasoning_content is not None:
                    msg_entry["reasoning_content"] = reasoning_content
                if fn_calls:
                    msg_entry["tool_calls"] = [
                        {"id": cid, "type": "function", "function": {"name": name, "arguments": raw_args}}
                        for cid, name, raw_args in fn_calls
                    ]
                history.append(msg_entry)

            if not fn_calls:
                trace.append({"step": step, "no_tool_call": True, "text": assistant_text[:400]})
                history.append({
                    "role": "user",
                    "content": "Each response must include at least one tool call. Continue or call `finish`.",
                })
                continue

            finished = False
            post_user_msgs: list[str] = []

            def _append_tool_output(cid: str, out_str: str) -> None:
                if api_used == "responses":
                    history.append({"type": "function_call_output", "call_id": cid, "output": out_str})
                else:
                    history.append({"role": "tool", "tool_call_id": cid, "content": out_str})

            for cid, tname, raw_args in fn_calls:
                try:
                    args = json.loads(raw_args) if raw_args else {}
                except json.JSONDecodeError as exc:
                    out_str = f"Invalid JSON arguments: {exc}"
                    _append_tool_output(cid, out_str)
                    trace.append({"step": step, "tool": tname, "error": out_str})
                    continue

                if tname == "finish":
                    _append_tool_output(cid, "Task finished.")
                    trace.append({"step": step, "tool": "finish"})
                    exit_reason = "finish"
                    finished = True
                    continue

                if tname == "submit_tests":
                    code = str(args.get("submission", ""))
                    submitted_tests = code
                    submitted_versions.append(code)
                    c_work.exec(shlex.join(["mkdir", "-p", str(Path(dest_test).parent)])).check_returncode()
                    c_work.cp_text(code, dest_test)
                    msg = f"Submission received ({len(code)} bytes saved to {test_rel})."
                    if code_edits_count == 0:
                        msg += f" Now implement the solution in {workdir} before calling `run_tests`."
                    _append_tool_output(cid, msg)
                    trace.append({"step": step, "tool": "submit_tests", "version": len(submitted_versions), "bytes": len(code)})
                    continue

                if tname in ("write_code_file", "replace_in_code_file"):
                    if not submitted_versions:
                        out_str = "Rejected: TDD requires calling `submit_tests` first before editing production code."
                        _append_tool_output(cid, out_str)
                        trace.append({"step": step, "tool": tname, "rejected": "test_first_required"})
                        continue
                    rel_fp = _normalize_rel_path(str(args.get("file_path", "")), workdir)
                    if not rel_fp or rel_fp == test_rel or ".." in Path(rel_fp).parts:
                        out_str = f"Rejected: invalid or test file path '{rel_fp}'. Use `submit_tests` for {test_rel}."
                        _append_tool_output(cid, out_str)
                        continue
                    abs_fp = f"{workdir}/{rel_fp}"
                    if tname == "write_code_file":
                        content = str(args.get("content", ""))
                        if Path(abs_fp).parent != Path(workdir):
                            c_work.exec(shlex.join(["mkdir", "-p", str(Path(abs_fp).parent)])).check_returncode()
                        c_work.cp_text(content, abs_fp)
                        code_edits_count += 1
                        out_str = f"Wrote {len(content)} bytes to {rel_fp}."
                        trace.append({"step": step, "tool": tname, "file_path": rel_fp, "bytes": len(content)})
                    else:
                        old_s = str(args.get("old_str", ""))
                        new_s = str(args.get("new_str", ""))
                        p_read = c_work.exec(shlex.join(["cat", abs_fp]), timeout=30)
                        if p_read.returncode != 0:
                            out_str = f"Error: file {rel_fp} not found."
                        else:
                            cur_txt = p_read.stdout
                            cnt = cur_txt.count(old_s) if old_s else 0
                            if cnt != 1:
                                out_str = f"Error: old_str matched {cnt} times in {rel_fp} (must match exactly once)."
                            else:
                                c_work.cp_text(cur_txt.replace(old_s, new_s, 1), abs_fp)
                                code_edits_count += 1
                                out_str = f"Replaced 1 occurrence in {rel_fp}."
                                trace.append({"step": step, "tool": tname, "file_path": rel_fp})
                    _append_tool_output(cid, out_str)
                    continue

                if tname == "run_tests":
                    if n_executions >= execution_limit:
                        _append_tool_output(cid, "run_tests skipped: execution limit reached.")
                        post_user_msgs.append(_EXEC_LIMIT_MSG)
                        exit_reason = "execution_limit"
                        finished = True
                        trace.append({"step": step, "tool": "run_tests", "limit_reached": True})
                        continue
                    if not submitted_tests.strip() or code_edits_count == 0:
                        _append_tool_output(
                            cid,
                            "run_tests skipped: submit both tests (`submit_tests`) and code files before calling `run_tests`.",
                        )
                        trace.append({"step": step, "tool": "run_tests", "missing_submission": True})
                        continue
                    cmd = (
                        f"PYTHONPATH={shlex.quote(pythonpath)} PYTHONDONTWRITEBYTECODE=1 "
                        f"python3 -m pytest -q --no-header --tb=short --disable-warnings {shlex.quote(test_rel)}"
                    )
                    try:
                        proc = c_work.exec(cmd, timeout=cmd_timeout_s)
                        rc, out_txt = proc.returncode, proc.stdout
                    except subprocess.TimeoutExpired:
                        rc, out_txt = -1, f"[TIMEOUT after {cmd_timeout_s}s]"
                    n_executions += 1
                    _append_tool_output(cid, _truncate_obs(rc, out_txt))
                    post_user_msgs.append(exec_success_msg if rc == 0 else _EXEC_FAILURE_MSG)
                    trace.append({"step": step, "tool": "run_tests", "exec_idx": n_executions, "rc": rc, "out_tail": out_txt[-600:]})
                    continue

                if tname == "inspect_structure":
                    fp = str(args.get("file_path", ""))
                    out_str = _inspect_structure_in_container(c_work, fp) if fp else "Please provide file_path."
                    _append_tool_output(cid, out_str[:10000])
                    trace.append({"step": step, "tool": "inspect_structure", "file_path": fp})
                    continue

                try:
                    if tname == "search_command":
                        cmd = compile_search_command(args)
                    elif tname == "read_files":
                        cmd = compile_read_files(args).replace("python - <<'PY'", "python3 - <<'PY'", 1)
                    elif tname == "list_files":
                        cmd = compile_list_files(args).replace("python - <<'PY'", "python3 - <<'PY'", 1)
                    else:
                        raise ValueError(f"Unknown tool: {tname}")
                    proc = c_work.exec(cmd, timeout=60)
                    out_str = _truncate_obs(proc.returncode, proc.stdout)
                except subprocess.TimeoutExpired:
                    out_str = "<returncode>-1</returncode>\n<output>\n[TIMEOUT after 60s]\n</output>"
                except Exception as exc:
                    out_str = f"<returncode>-1</returncode>\n<output>\n{exc}\n</output>"

                _append_tool_output(cid, out_str)
                trace.append({"step": step, "tool": tname})

            for msg in post_user_msgs:
                history.append({"role": "user", "content": msg})
            if finished:
                break

    # Persist artifacts (both Test-First v01 and Final co-refined test)
    (out_dir / "trace.json").write_text(json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    v01_code = submitted_versions[0] if submitted_versions else ""
    if v01_code:
        (out_dir / "test_v01.py").write_text(v01_code, encoding="utf-8")
    final_test_file = out_dir / "test_by_agent.py"
    final_test_file.write_text(submitted_tests, encoding="utf-8")

    if exit_reason == "wall_time_limit" and not submitted_tests.strip():
        status = "timeout"
        reason = f"wall_time_limit ({wall_time_limit_s}s) reached before any test submission"

    # Phase 2: Grade final test_by_agent.py on c_sub (and c_gold when available)
    delivered = PytestRun(issue="no_tests")
    rp_stdout = ""
    gold_eval = GoldEvalResult(evaluated=False)

    if submitted_tests.strip():
        dest_container = f"{workdir}/{test_rel}"
        with open_patched_container(instance) as c_sub:
            if Path(dest_container).parent != Path(workdir):
                c_sub.exec(shlex.join(["mkdir", "-p", str(Path(dest_container).parent)])).check_returncode()
            c_sub.cp_to(final_test_file, dest_container)
            rp_stdout, delivered = run_generated_pytest(
                c_sub,
                [dest_container],
                timeout_s=pytest_timeout_s,
                pythonpath=pythonpath,
            )
        (out_dir / "pytest_on_buggy.txt").write_text(rp_stdout, encoding="utf-8")
        if delivered.issue == "timeout":
            status = "timeout"
            reason = f"pytest on c_sub exceeded {pytest_timeout_s}s"
        else:
            gold_eval = evaluate_pytest_files_on_gold(
                instance,
                {dest_container: final_test_file},
                delivered,
                timeout_s=pytest_timeout_s,
                extra_pythonpath=f"{workdir}/src" if is_from_scratch else "",
            )
    else:
        (out_dir / "pytest_on_buggy.txt").write_text("[no tests submitted by TDD-Agent]\n", encoding="utf-8")

    return MethodResult(
        id=instance.id,
        benchmark=instance.benchmark,
        model=instance.model,
        slug=instance.slug,
        language=instance.language,
        method="tdd_agent",
        status=status,
        duration_s=time.time() - t0,
        token_usage=llm.usage_snapshot(),
        cost_usd=llm.cost_usd(),
        buggy_signal_count=len(delivered.failed_tests),
        buggy_passed_count=delivered.passed,
        generated_artifact_bytes=final_test_file.stat().st_size if final_test_file.is_file() else 0,
        gold_eval=gold_eval,
        reason=reason,
        details={
            "exit_reason": exit_reason,
            "n_steps": n_steps,
            "n_executions": n_executions,
            "n_test_submissions": len(submitted_versions),
            "n_code_edits": code_edits_count,
            "v01_bytes": len(v01_code),
            "test_rel": test_rel,
            "pytest_counts": delivered.to_dict(),
        },
    )
