"""Bind usage excerpts to committed sources from a different test directory."""

import subprocess

import pytest

from eviweave.usage_projection import (
    check_module_imports,
    project_imports,
    sibling_example,
    sibling_test_paths,
)


@pytest.fixture
def git(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True)

    git("init", "-q")
    return git


@pytest.fixture
def base(tmp_path, git):
    for path in (
        "core/src/read.ts",
        "other/src/read.js",
        "other/src/unread.ts",
        "core/src/render/index.tsx",
        "core/src/api.mts",
        "core/src/ambient.d.ts",
        "core/test/helper.js",
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("export const value = 1\n")
    git("add", ".")
    tree = git("write-tree").strip()
    (tmp_path / "core/src/new.ts").write_text("export const value = 2\n")
    git("add", ".")
    return git("ls-tree", "-r", "--name-only", tree).splitlines()


def test_preserve_ambiguous_stems_and_developer_js_spelling(base):
    usage = """
    import { value } from '../src/read.js'
    const again = require('../src/read.js')
    const view = await import('./src/render')
    """
    rows = project_imports("/app/core/test/unit/probe.ts", reversed(base), usage)
    assert rows.splitlines()[1:] == [
        "../src/read.js -> core/src/read.ts -> ../../src/read.js",
        "./src/render -> core/src/render/index.tsx -> ../../src/render/index",
        "../src/read.js -> other/src/read.js -> ../../../other/src/read.js",
    ]


def test_exact_project_paths_and_adjacent_file(base):
    usage = """--- U1 source /app/core/src/read.ts
    import '/app/core/src/api.mjs'
    See other/src/unread.ts
    """
    rows = project_imports("/app/core/src/probe.js", base, usage)
    assert rows.splitlines()[1:] == [
        "/app/core/src/api.mjs -> core/src/api.mts -> ./api.mjs",
        "/app/core/src/read.ts -> core/src/read.ts -> ./read.ts",
        "other/src/unread.ts -> other/src/unread.ts -> ../../other/src/unread.ts",
    ]


def test_budget_keeps_complete_mappings_including_their_relative_path(base):
    args = "/app/core/test/unit/probe.ts", base, "import '../src/read.js'"
    title, first, second = project_imports(*args).splitlines()
    one = f"{title}\n{first}"
    assert project_imports(*args, budget=len(one) - 1) == ""
    assert project_imports(*args, budget=len(one)) == one
    assert project_imports(*args, budget=len(one) + len(second)) == one


def test_no_uncommitted_declarations_tests_or_unmentioned_sources(base):
    usage = """
    import newValue from './src/new.js'
    import './src/ambient.d.ts'
    import './test/helper'
    import 'read'
    import './readExtra'
    """
    assert project_imports("/app/example.cjs", base, usage) == ""
    assert project_imports("/app/test.py", base, "core/src/read.ts") == ""


def test_siblings_use_only_post_patch_files_in_the_slot_directory(tmp_path, git):
    folder = tmp_path / "lib/__tests"
    folder.mkdir(parents=True)
    for name in ("deleted.js", "old.js", "changed.ts"):
        (folder / name).write_text(f"run('{name}')\n")
    git("add", ".")
    old = git("write-tree").strip()
    (folder / "deleted.js").unlink()
    (folder / "old.js").rename(folder / "renamed.js")
    (folder / "changed.ts").write_text("run('new')\n")
    for path in (
        "lib/__tests/new case.js",
        "lib/__tests/data.json",
        "lib/__tests/types.d.ts",
        "lib/__tests/other.py",
        "lib/__tests/nested/more.js",
        "lib/driver.ts",
        "lib/driver.spec.ts",
        "fixtures/input.js",
    ):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("example()\n")
    git("add", ".")
    patch = git("diff", "--cached", "-M", old)
    assert sibling_test_paths("/app/lib/__tests/probe.ts", patch) == [
        "lib/__tests/changed.ts",
        "lib/__tests/new case.js",
        "lib/__tests/renamed.js",
    ]
    assert sibling_test_paths("/app/lib/probe.spec.ts", patch) == ["lib/driver.spec.ts"]
    assert sibling_test_paths("/app/fixtures/probe.js", patch) == []


def test_late_usage_keeps_real_import_setup_and_call_within_budget():
    opening = "import { Queue } from '../queue.js'\nconst q = new Queue(2)\n"
    use = "const item = makeItem()\nq.enqueue(item, { priority: 3 })\n"
    sources = {
        "a.test.ts": "it('enqueue with priority', () => {})\n",
        "b.test.ts": opening + "q.flush()\n" * 300 + use + "q.clear()\n" * 300,
    }
    text = sibling_example(sources, "How does enqueue handle priority?", budget=320)
    assert len(text) <= 320
    assert text.startswith("--- b.test.ts\n" + opening)
    assert "excerpt omitted" in text
    assert use in text


def test_real_python_call_wins_over_mentions_and_comments():
    query = "How does reschedule preserve an existing deadline?"
    sources = {
        "test_other.py": "run()  # reschedule(deadline)\nfrom clock import reschedule\n",
        "test_clock.py": "from clock import Timer\nclock = Timer()\nclock.reschedule(30)\n",
    }
    assert (
        sibling_example(sources, query)
        == "--- test_clock.py\n" + sources["test_clock.py"]
    )
    assert sibling_example({"other.py": sources["test_other.py"]}, query) == ""
    assert sibling_example(sources, query, budget=12) == ""
    assert sibling_example({}, query) == ""


def test_local_named_imports_stay_with_their_module(tmp_path, git):
    """Verify the diagnosis and executable alternatives against a real ESM loader."""
    (tmp_path / "nested").mkdir()
    (tmp_path / "value.mjs").write_text("export default { read: () => 7 }")
    (tmp_path / "api.mjs").write_text(
        "import v from './value.mjs'; const fn = v.read; export {fn as read};"
    )
    git("add", ".")
    tree = git("write-tree").strip()
    slot = "/app/nested/probe.mjs"

    def read(path):
        return git("show", f"{tree}:{path}")

    def execute(code):
        return subprocess.run(
            ["node", "--input-type=module", "--eval", code],
            cwd=tmp_path / "nested",
            check=False,
            capture_output=True,
            text=True,
        )

    bad = "import v, { read as f } from '../value.mjs'"
    assert execute(bad).returncode != 0
    error = check_module_imports(slot, bad, read)
    assert "no named export read" in error
    assert "import api from '../value.mjs'" in error
    for code in (
        "import v from '../value.mjs'; console.log(v.read())",
        "import { read as f } from '../api.mjs'; console.log(f())",
    ):
        assert check_module_imports(slot, code, read) is None
        assert execute(code).stdout == "7\n"
    # A modified entry point may have regressed. Keep that failure observable.
    assert check_module_imports(slot, bad, read, {"value.mjs"}) is None


def test_keep_unresolved_and_type_only_imports_for_native_execution():
    slot = "/app/test/probe.ts"
    files = {
        "all.js": "export * from './inner.js'; export const x = 1",
        "legacy.js": "module.exports = getApi()",
        "default.js": "export default {}",
        "module.ts": "export function read() {}; export const N = 1, M = 2;",
    }
    code = """
    import { read as a } from '../all.js';
    import { read as b } from '../legacy.js';
    import { read as c } from '../module.js';
    import { read, M } from '../module.ts';
    import { type Result } from '../default.js';
    """
    assert check_module_imports(slot, code, files.get) is None
    missing = "import { fetch } from '../module.ts'"
    assert "Available exports: M, N, read" in check_module_imports(
        slot, missing, files.get
    )
