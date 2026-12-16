"""Unobserved control choices from two imported clients of one declaration."""

import pytest

from eviweave.guard_interactions import guard_interactions
from tests.test_role_materials import catalog

SOURCE = b"""def accept(size, *, limit):
    if size < limit:
        return 'small'
    return 'other'
"""
CLIENT = "from pkg.policy import accept as check\nprint(check(4, limit=5))"
PEER = "from pkg.policy import accept\nprint(accept(limit=6, size=5))"


def edits(*clients, source=SOURCE, paths=("/app/pkg/policy.py",), issues=None):
    index = catalog(
        ("U1", "direct_script", clients[0]),
        *((f"X{i}", "repository_test", text) for i, text in enumerate(clients[1:], 1)),
        issue="check size and limit",
        path="/app/test.py",
    )
    hosts = [p for p in index.routes if p.calls[0][0] == "U1"]
    return list(
        guard_interactions(
            index,
            hosts,
            [(p, source) for p in paths],
            issues=[] if issues is None else issues,
        )
    )


def test_keyword_and_alias_cross_at_the_nearest_independent_boundary():
    far = PEER.replace("6, size=5", "9, size=8")
    (change,) = edits(CLIENT, far, PEER)
    assert change.kind == "condition" and change.consumer == change.at
    assert change.donor[0] == "X2"
    assert change.conditions[-1] == ("change", "size", 4, 5)
    assert "check(5, limit=5)" in change.variant
    assert CLIENT.encode()[slice(*change.delta.span)] == b"4"
    # Once either branch has its own witness there is no missing outcome.
    assert not edits(CLIENT, far, PEER, PEER.replace("size=5", "size=6"))


def test_complementary_boolean_switches_keep_one_shared_guard():
    source = b"def accept(x, y):\n    return 2 if x and y else 0"
    a = "from pkg.policy import accept\nprint(accept(True,y=False))"
    b = "from pkg.policy import accept\nprint(accept(False, True))"
    (change,) = edits(a, b, source=source)
    assert change.conditions[-1] == ("change", "y", False, True)
    assert "accept(True,y=True)" in change.variant
    assert "return 2" not in change.variant
    assert not edits(a, b.replace("True", "1"), source=source)


@pytest.mark.parametrize(
    "peer",
    [
        PEER.replace("print", "accept = other\nprint"),
        PEER.replace("print", "def use(accept):\n    print"),
        PEER.replace("pkg.policy", "other.policy"),
        PEER.replace("pkg.policy", ".pkg.policy"),
        PEER.replace("size=5", "**kwargs"),
        PEER.replace("limit=6, size=5", "5,6"),
    ],
)
def test_shadows_wrong_modules_and_open_inputs_do_not_witness_an_argument(peer):
    assert not edits(CLIENT, peer)


@pytest.mark.parametrize("module", [".policy", "pkg.policy"])
def test_shared_scope_keeps_relative_defaults_separate_from_explicit_guards(module):
    from eviweave.input_bindings import input_bindings

    index = catalog(
        ("U1", "direct_script", CLIENT.replace("pkg.policy", module)),
        ("X1", "repository_test", f"from {module} import accept\nprint(accept(4))"),
        ("X2", "repository_test", PEER),
        issue="size and limit",
        path="/app/pkg/test.py",
    )
    sources = [("/app/pkg/policy.py", SOURCE.replace(b"limit):", b"limit=10):"))]
    (binding,) = input_bindings(index, sources)
    assert binding["default"]["value"] == "10"
    hosts = [p for p in index.routes if p.calls[0][0] == "U1"]
    guards = list(guard_interactions(index, hosts, sources, issues=[]))
    assert [g.donor[0] for g in guards] == (["X2"] if module == "pkg.policy" else [])


def test_ambiguous_sources_and_modified_formal_are_not_an_entry_guard():
    assert not edits(
        CLIENT, PEER, paths=("/p/pkg/policy.py", "/q/pkg/policy/__init__.py")
    )
    assert not edits(
        CLIENT, PEER, source=SOURCE.replace(b"if size", b"size += 1\n    if size")
    )
    assert not edits(CLIENT, PEER, source=SOURCE + b"accept = something_else")
    diagnostics = []
    assert not edits(CLIENT, PEER, source=b"def accept(", issues=diagnostics)
    assert diagnostics[0]["kind"] == "guard_source_parse_error"


def test_entry_condition_reaches_live_program_ranking():
    from tests.path_fixtures import proposals

    rows = proposals(
        CLIENT, PEER, suffix="py", sources=[("/app/pkg/policy.py", SOURCE)]
    )
    (hit,) = [r for r in rows if r["path"]["kind"] == "condition"]
    assert hit["path"]["conditions"][0] == (
        "guard",
        "/app/pkg/policy.py",
        2,
        "size < limit",
    )
    assert "check(5, limit=5)" in hit["variant"]


@pytest.mark.parametrize(
    "prefix",
    [
        "if False: ",
        "while False: ",
        "False and ",
        "raise ValueError()\n",
        "if True: raise ValueError()\n",
        "def use():\n    return\n    ",
        "def use(x):\n    if x: return\n    else: raise ValueError()\n    ",
        "for x in xs:\n    break\n    ",
        "for x in xs:\n    continue\n    ",
    ],
)
def test_dead_calls_cannot_supply_or_close_a_guard(prefix):
    dead = PEER.replace("print(", prefix + "print(")
    assert not edits(CLIENT, dead)
    assert not edits(CLIENT.replace("print(", prefix + "print("), PEER)
    (edit,) = edits(CLIENT, PEER, dead.replace("size=5", "size=6"))
    assert edit.donor[0] == "X1"


@pytest.mark.parametrize(
    "prefix",
    [
        "def helper(): return\n",
        "if unknown: raise ValueError()\n",
        "try:\n    raise ValueError()\nexcept ValueError:\n    ",
        "def use():\n    return ",
    ],
)
def test_a_local_exit_preserves_reachable_calls(prefix):
    (edit,) = edits(CLIENT, PEER.replace("print(", prefix + "print("))
    assert edit.donor[0] == "X1"


def test_runtime_guard_crossing_requires_both_actual_arguments():
    from tests.path_fixtures import proposals
    from tests.test_checkpoint_reach import measured

    rows = proposals(
        CLIENT, PEER, suffix="py", sources=[("/app/pkg/policy.py", SOURCE)]
    )
    (path,) = [r["path"] for r in rows if r["path"]["kind"] == "condition"]
    body = (
        SOURCE.decode()
        + """
def observe(changed, point):
    size = 5 if changed else 4
    point('input', None, size)
    result = point.run('operation', None, lambda: point.call(None, accept, size, limit=5))
    return point.run('read', None, lambda: result)
"""
    )
    assert measured(path, body)["reached"]
    assert (
        "original:unread_result"
        in measured(path, body.replace("lambda: result", "lambda: None"))["issues"]
    )
    for code in [body.replace("5 if", "3 if"), body.replace("limit=5", "limit=6")]:
        assert "transferred:wrong_guard_arguments" in measured(path, code)["issues"]
