"""A named JS entry remains the same public module under its TypeScript spelling."""

import pytest

from eviweave.probe import (
    has_patch_private_imports,
    patch_added_import_paths,
    private_module_paths,
    wrap_stage3_atomic_test,
)

SLOT = "/app/tests/probe.test.ts"


@pytest.mark.parametrize(
    ("source", "public"),
    [
        ("foo.ts", "foo.js"),
        ("foo.tsx", "foo.js"),
        ("foo.tsx", "foo.jsx"),
        ("foo.mts", "foo.mjs"),
        ("foo.cts", "foo.cjs"),
    ],
)
def test_public_emitted_name_covers_the_source_and_extensionless_import(source, public):
    added = patch_added_import_paths(["src/" + source])
    issue = f"Expose the entry point in {public}."
    assert private_module_paths(added, issue) == []
    for spec in (source, public, "foo"):
        result = wrap_stage3_atomic_test(
            {
                "imports": f"import {{ run }} from '../src/{spec}';",
                "body": "return run();",
            },
            slot_dest=SLOT,
            slot_cmd="vitest",
            patch_added_files=added,
            issue_text=issue,
        )
        assert result["ok"], result


def test_public_alias_requires_the_right_directory_or_a_unique_filename():
    added = patch_added_import_paths(["src/foo.ts", "compat/foo.ts"])
    assert private_module_paths(added, "Expose foo.js") == [
        "/app/compat/foo.ts",
        "/app/src/foo.ts",
    ]
    issue = "Expose ./src/foo.js"
    assert private_module_paths(added, issue) == ["/app/compat/foo.ts"]
    for directory, private in (("src", False), ("compat", True)):
        for name in ("foo", "foo.ts", "foo.js"):
            code = f"const api = require('../{directory}/{name}');"
            assert (
                has_patch_private_imports(
                    code, file_path=SLOT, patch_added_files=added, issue_text=issue
                )
                is private
            )
            assert has_patch_private_imports(
                code,
                file_path=SLOT,
                patch_added_files=added,
                issue_text="Expose foo.js",
            )


def test_directory_and_index_use_the_same_owner_until_shadowed():
    added = patch_added_import_paths(["src/feature/index.ts"])
    for issue in ("Use src/feature/index.js", "Use src/feature"):
        assert private_module_paths(added, issue) == []
        for name in ("feature", "feature/index.ts", "feature/index"):
            assert not has_patch_private_imports(
                f"import '../src/{name}';",
                file_path=SLOT,
                patch_added_files=added,
                issue_text=issue,
            )

    added |= patch_added_import_paths(["src/feature.ts"])
    issue = "Use src/feature/index.js"
    assert private_module_paths(added, issue) == ["/app/src/feature.ts"]
    assert has_patch_private_imports(
        "import '../src/feature';",
        file_path=SLOT,
        patch_added_files=added,
        issue_text=issue,
    )


def test_unrelated_file_types_do_not_grant_an_alias():
    added = patch_added_import_paths(["src/foo.ts", "src/foo.py"])
    issue = "Use src/foo.cjs or src/foo.js.map."
    assert private_module_paths(added, issue) == ["/app/src/foo.py", "/app/src/foo.ts"]
    assert has_patch_private_imports(
        "import '../src/foo';",
        file_path=SLOT,
        patch_added_files=added,
        issue_text=issue,
    )
    assert private_module_paths(added, "Use src/foo.js") == ["/app/src/foo.py"]
