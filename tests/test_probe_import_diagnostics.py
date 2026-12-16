from eviweave.probe import (
    has_patch_private_imports,
    patch_added_import_paths,
    private_module_paths,
    wrap_stage3_atomic_test,
)


def test_private_import_names_do_not_depend_on_alias_and_cover_the_body():
    added = patch_added_import_paths(["src/pkg/first.py", "src/pkg/second.py"])
    slot = "/app/src/pkg/probe.py"
    imports = "import pkg.first as first_alias\nfrom pkg import first as another"
    body = "from . import second as second_alias\nreturn second_alias.run(first_alias)"
    result = wrap_stage3_atomic_test(
        {"imports": imports, "body": body},
        slot_dest=slot,
        slot_cmd="pytest",
        patch_added_files=added,
    )
    assert not result["ok"] and result["reason"] == "patch_private_import"
    assert result["detail"].count("pkg.first") == 1
    assert ".second" in result["detail"]
    assert (
        "first_alias" not in result["detail"] and "second_alias" not in result["detail"]
    )
    assert has_patch_private_imports(
        "import pkg.first", file_path=slot, patch_added_files=added
    )


def test_issue_named_modules_and_nonproduction_paths_are_not_advertised_as_private():
    added = patch_added_import_paths(
        [
            "src/pkg/api.py",
            "src/pkg/utils.py",
            "src/pkg/code.py",
            "tests/check.py",
            "docs/example.js",
            "config.json",
        ]
    )
    issue = "Use pkg.api and the exported functions from utils.py."
    assert private_module_paths(added, issue) == ["/app/src/pkg/code.py"]
    assert not has_patch_private_imports(
        "from pkg.api import api\nfrom pkg import utils",
        file_path="/app/tests/test_public.py",
        patch_added_files=added,
        issue_text=issue,
    )


def test_javascript_diagnostic_uses_original_specifier_and_keeps_unique_issue_alias():
    added = patch_added_import_paths(["src/new.ts", "src/helper.ts"])
    issue = "The public entry point is new.js."
    assert private_module_paths(added, issue) == ["/app/src/helper.ts"]
    result = wrap_stage3_atomic_test(
        {
            "imports": "import { a } from './new.js';\nimport { b } from './helper.js';",
            "body": "return b(a);",
        },
        slot_dest="/app/src/test.ts",
        slot_cmd="vitest",
        patch_added_files=added,
        issue_text=issue,
    )
    assert not result["ok"] and result["reason"] == "patch_private_import"
    assert "./helper.js" in result["detail"] and "./new.js" not in result["detail"]
    added |= patch_added_import_paths(["compat/new.ts"])
    assert private_module_paths(added, issue) == [
        "/app/compat/new.ts",
        "/app/src/helper.ts",
        "/app/src/new.ts",
    ]
