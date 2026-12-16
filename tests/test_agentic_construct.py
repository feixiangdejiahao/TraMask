"""Tests for `eviweave.agentic_construct` (diff manifest, public-API guard, pacing, real probe execution)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from eviweave.agentic_construct import (
    format_prod_diff_manifest,
    read_patch_diff_lines,
    run_agentic_construct,
    split_prod_patch_by_file,
)
from eviweave.probe import (
    check_probe_import_guard,
    extract_imported_symbols,
    extract_patch_added_symbols,
    find_test_module_imports,
    parse_graft_observations,
)

SAMPLE_PATCH = """diff --git a/src/core.py b/src/core.py
--- a/src/core.py
+++ b/src/core.py
@@ -10,2 +10,9 @@ def compute(x):
+def _internal_helper(x):
+    return x + 1
+
+def public_spec_api(x):
+    return _internal_helper(x)
diff --git a/tests/test_core.py b/tests/test_core.py
--- a/tests/test_core.py
+++ b/tests/test_core.py
@@ -1,1 +1,4 @@
+def test_basic():
+    assert True
"""


def test_split_manifest_and_read_patch_diff():
    prod_files = split_prod_patch_by_file(SAMPLE_PATCH)
    assert [rel for rel, _ in prod_files] == ["src/core.py"]
    manifest = format_prod_diff_manifest(prod_files)
    assert "src/core.py" in manifest
    assert "@@ -10,2 +10,9 @@ def compute(x):" in manifest
    assert "test_core.py" not in manifest

    page = read_patch_diff_lines(dict(prod_files), rel_path="core.py", start_line=1, end_line=10)
    assert "PATCH DIFF src/core.py" in page
    assert "def _internal_helper" in page


def test_public_api_guard_blocks_private_patch_symbols_and_test_modules():
    prod_files = split_prod_patch_by_file(SAMPLE_PATCH)
    added = extract_patch_added_symbols(prod_files[0][1])
    assert "_internal_helper" in added and "public_spec_api" in added
    assert extract_imported_symbols("from src.core import _internal_helper as ih, public_spec_api") == [
        "_internal_helper",
        "public_spec_api",
    ]

    issue = "Implement `public_spec_api(x)` to transform values."
    # Patch-added private helper absent from base and issue -> blocked
    err = check_probe_import_guard(
        imports_code="from src.core import _internal_helper",
        body_code="return {'v': _internal_helper(1)}",
        patch_added_syms=added,
        issue_text=issue,
        symbol_exists_in_base=lambda s: False,
    )
    assert err and "_internal_helper" in err

    # Spec-named new API -> allowed even if absent from base
    assert (
        check_probe_import_guard(
            imports_code="from src.core import public_spec_api",
            body_code="return {'v': public_spec_api(1)}",
            patch_added_syms=added,
            issue_text=issue,
            symbol_exists_in_base=lambda s: False,
        )
        is None
    )

    # Test module imports (Python & JS/TS) -> blocked
    assert find_test_module_imports("import test_rrule\nfrom tests.test_a import Helper") == [
        "test_rrule",
        "tests.test_a",
    ]
    assert find_test_module_imports("import { x } from '../__tests__/helper.test';") == [
        "../__tests__/helper.test"
    ]
    err_t = check_probe_import_guard(
        imports_code="import test_rrule",
        body_code="return {'ok': True}",
        patch_added_syms=added,
        issue_text=issue,
        symbol_exists_in_base=lambda s: True,
    )
    assert err_t and "test_rrule" in err_t

    # Multiline parenthesized Python imports and inline imports inside `body_code` are also caught
    multiline_imp = "from src.core import (\n    public_spec_api,\n    _internal_helper,\n)"
    assert "_internal_helper" in extract_imported_symbols(multiline_imp)
    err_multi = check_probe_import_guard(
        imports_code=multiline_imp,
        body_code="return {'v': 1}",
        patch_added_syms=added,
        issue_text=issue,
        symbol_exists_in_base=lambda s: False,
    )
    assert err_multi and "_internal_helper" in err_multi

    err_body = check_probe_import_guard(
        imports_code="",
        body_code="from src.core import _internal_helper\nreturn {'v': _internal_helper(1)}",
        patch_added_syms=added,
        issue_text=issue,
        symbol_exists_in_base=lambda s: False,
    )
    assert err_body and "_internal_helper" in err_body


def test_multiline_reexports_and_mixed_default_named_imports():
    changed = extract_patch_added_symbols(
        "@@ -1,4 +1,5 @@\n"
        " export {\n"
        "   existing,\n"
        "+  build as newBuilder,\n"
        " } from './builder.js';\n"
        "+export {\n"
        "+  inspect as inspectOutput,\n"
        "+} from './internal.js';\n"
    )
    assert changed == {"newBuilder", "inspectOutput"}
    imports = "import Builder, { existing, newBuilder as build } from './index.js';"
    assert extract_imported_symbols(imports) == ["existing", "newBuilder"]
    reason = check_probe_import_guard(
        imports_code=imports,
        body_code="return { value: build() }",
        patch_added_syms=changed,
        issue_text="Extend Builder.",
        symbol_exists_in_base=lambda _name: False,
    )
    assert reason and "newBuilder" in reason


def test_run_agentic_construct_pacing_guard_and_real_python_execution(tmp_path: Path):
    def _mk_tc(cid: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
        return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}

    first_id = "recompute_from_previous_value_once"
    second_id = "recompute_from_previous_value_twice"
    scripted_turns = [
        [_mk_tc("t1", "read_patch_diff", {"path": "src/core.py"})],
        [_mk_tc("t2", "read_file", {"path": "src/core.py", "version": "delivered"})],
        [_mk_tc("t3", "search_repo", {"pattern": "compute", "version": "base"})],
        [_mk_tc("t4", "read_file", {"path": "src/new_only.py", "version": "delivered"})],
        [_mk_tc("t5", "read_file", {"path": "src/core.py", "version": "base"})],  # triggers PHASE_GATE!
        [
            _mk_tc(
                "t6a",
                "run_probe_test",
                {
                    "test_id": "bad_priv",
                    "target_clause": "c",
                    "tested_interaction": "i",
                    "obs_schema": "k",
                    "imports": "from src.core import _internal_helper",
                    "body": "return {'v': 1}",
                },
            ),
            _mk_tc(
                "t6b",
                "run_probe_test",
                {
                    "test_id": "bad_test",
                    "target_clause": "c",
                    "tested_interaction": "i",
                    "obs_schema": "k",
                    "imports": "import test_core",
                    "body": "return {'v': 1}",
                },
            ),
        ],
        [
            _mk_tc(
                "t7a",
                "run_probe_test",
                {
                    "test_id": first_id,
                    "target_clause": "clause 1",
                    "tested_interaction": "basic arithmetic",
                    "obs_schema": "sum:int",
                    "imports": "import math",
                    "body": "return {'sum': int(math.sqrt(9)) + 1}",
                },
            ),
            _mk_tc(
                "t7a_repeat",
                "run_probe_test",
                {
                    "test_id": first_id,
                    "target_clause": "clause 1",
                    "tested_interaction": "bad second draft",
                    "obs_schema": "sum:int",
                    "imports": "",
                    "body": "return {'sum': missing_name}",
                },
            ),
            _mk_tc(
                "t7b",
                "run_probe_test",
                {
                    "test_id": second_id,
                    "target_clause": "clause 2",
                    "tested_interaction": "string join",
                    "obs_schema": "joined:str",
                    "imports": "import json",
                    "body": "return {'joined': json.dumps([1, 2])}",
                },
            ),
        ],
    ]
    turn_idx = {"i": 0}
    seen_tool_msgs: list[str] = []

    def _chat_turn(messages, tools, agent_dir: Path, turn_tag: str) -> dict[str, Any]:
        assert "[P6 |" in messages[1]["content"] and "[P1 |" not in messages[1]["content"]
        for m in messages:
            if m.get("role") == "tool" and m.get("content") not in seen_tool_msgs:
                seen_tool_msgs.append(str(m.get("content")))
        idx = turn_idx["i"]
        turn_idx["i"] += 1
        tcs = scripted_turns[idx] if idx < len(scripted_turns) else []
        return {
            "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": tcs}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120, "prompt_tokens_details": {"cached_tokens": 80}},
        }

    def _exec_real_python_probe(cid: str, code: str, edir: Path) -> dict[str, Any]:
        edir.mkdir(parents=True, exist_ok=True)
        test_file = edir / "test_probe.py"
        test_file.write_text(code)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-s", str(test_file)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        out = proc.stdout + "\n" + proc.stderr
        return {
            "status": "completed",
            "returncode": proc.returncode,
            "arms": parse_graft_observations(out),
            "output_tail": out[-2000:],
        }

    d_slot = {"files": [{"destination": "/app/tests/test_eviweave_s3.py"}], "command": "pytest tests/test_eviweave_s3.py"}
    admitted, disc_ctx, stats = run_agentic_construct(
        case_id="S999",
        issue_text="Implement `public_spec_api(x)`.",
        submitted_patch=SAMPLE_PATCH,
        patch_added_files=set(),
        pairs=[{"rank": 6}],
        delivered_slot=d_slot,
        out_dir=tmp_path / "s3",
        read_repo_lines=lambda ver, rel, s, e: f"FILE {rel} ({ver})",
        search_repo=lambda ver, pat, pfx: "src/core.py:10:def compute(x):",
        symbol_exists_in_base=lambda sym: False,
        file_exists_in_base=lambda rel: rel == "src/core.py",
        exec_probe=_exec_real_python_probe,
        chat_turn_fn=_chat_turn,
        max_tests=2,
        max_turns=8,
    )

    assert len(admitted) == 2
    assert admitted[0]["candidate_id"] == f"S999-S3_{first_id}"
    assert admitted[0]["delivered_graft_ev"]["value"] == {"sum": 4}
    assert admitted[1]["candidate_id"] == f"S999-S3_{second_id}"
    assert admitted[1]["delivered_graft_ev"]["value"] == {"joined": "[1, 2]"}
    attempts = disc_ctx["probe_attempts"]
    assert [a["align_status"] for a in attempts] == ["ok", "setup_error", "ok"]
    assert len({a["exec_dir"] for a in attempts}) == 3
    for candidate, attempt in zip(admitted, (attempts[0], attempts[2])):
        spec = disc_ctx["admitted_specs"][candidate["candidate_id"]]
        assert spec["exec_dir"] == candidate["exec_dir"] == attempt["exec_dir"]
        code = (tmp_path / "s3" / "exec" / spec["exec_dir"] / "test_probe.py").read_text()
        assert code == candidate["graft_arm_code"]
    assert stats["phase_gate_rejects"] == 1
    assert stats["guard_rejects"] == 2
    assert stats["turns"] == 7
    assert any("PHASE_GATE:" in m for m in seen_tool_msgs)
    assert disc_ctx["base_safe_files"] == ["src/core.py"]
    assert sorted(disc_ctx["verified_imports"]) == ["import json", "import math"]
    assert (tmp_path / "s3" / "discovered_context.json").is_file()
