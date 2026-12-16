"""Small, real shell and source examples for the restricted trajectory domain."""

from eviweave.invocations import commands
from eviweave.shell import inline_sources
from experiments.behavioral_masking.observation_ranking_20261214.static import recover


def material(*requests):
    actions = [{"id": str(i), "command": c} for i, c in enumerate(requests)]
    lexical = commands(actions)
    scripts = [
        {**s, "action_id": a["id"]}
        for a in actions
        for s in inline_sources(a["command"])["sources"]
    ]
    return recover(
        {
            "case": {"trial": "trial"},
            "state": {"changed": [], "files": {}, "initial": {}},
            "actions": actions,
            "scripts": scripts,
            "writes": lexical["source_literals"],
            "mutations": lexical["source_mutations"],
        }
    )


def test_inline_body_survives_redirect_without_any_execution_claim():
    programs, _, _, _, evidence = material(
        "node --input-type=module <<'JS'\nconsole.log(answer(3))\nJS"
    )
    (program,) = programs
    assert "answer(3)" in program["text"]
    assert not program["execution_actions"] and not program["execution_refs"]
    assert evidence["lexical_mentions"][program["carrier_ids"][0]] == ["0"]


def test_package_entry_and_version_interval():
    programs, _, _, _, evidence = material(
        "cat > /tmp/demo/main.go <<'GO'\npackage main\nfunc main(){println(1)}\nGO",
        "cat > /tmp/demo/main.go <<'GO'\npackage main\nfunc main(){println(2)}\nGO",
        "cat > /tmp/demo/other.go <<'GO'\npackage main\nfunc other(){println(3)}\nGO",
        "cd /tmp/demo && go run .",
    )
    (program,) = programs
    assert "println(2)" in program["text"]
    assert evidence["lexical_mentions"][program["carrier_ids"][0]] == ["3"]


def test_wrapped_script_uses_named_path_only():
    programs, _, _, _, _ = material(
        "cat > /tmp/a.ts <<'TS'\ncheck(1)\nTS",
        "cat > /tmp/b.ts <<'TS'\ncheck(2)\nTS",
        "pnpm exec tsx /tmp/a.ts /tmp/b.ts",
    )
    assert [p["path"] for p in programs] == ["/tmp/a.ts"]


def test_read_then_write_is_a_risk_flag_not_a_fixture_filter():
    from experiments.behavioral_masking.observation_ranking_20261214.audit_inputs import (
        read_then_write,
    )

    assert (
        read_then_write("old=open(p).read()\nopen(p,'w').write(old)")
        == "read_then_write"
    )
    assert (
        read_then_write("open(p,'w').write('fixture')\nassert open(p).read()") is None
    )
    assert read_then_write("dest.write_text(src.read_text())") is None
    assert read_then_write("if (") == "parse_error"
