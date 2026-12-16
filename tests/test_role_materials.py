"""Projection must retain a callable target and useful, locatable suppliers."""

from eviweave.behavior_paths import Uses
from eviweave.open_paths import _card, _links, _materials
from tests.path_fixtures import call_sites


def catalog(*entries, issue, prior=(), path="/app/test.ts"):
    programs = [
        {"id": label, "path": path, "name": label, "kind": kind, "text": text}
        for label, kind, text in entries
    ]
    ws = {
        "uses": [dict(p, label=p["id"]) for p in programs],
        "indices": [i for i, p in enumerate(programs) if p["id"].startswith("U")],
        "neighbors": [i for i, p in enumerate(programs) if p["id"].startswith("X")],
    }
    return Uses(ws, programs, call_sites(programs), prior, issue, {})


def test_source_only_configuration_keeps_byte_coordinates_but_never_takes_host_slot():
    config = "// λ\r\n\r\nconst settings = {timeout: 200, mode: 'α'};\r\n"
    index = catalog(
        ("U1", "direct_script", config),
        ("U2", "formal_test", "run(settings);"),
        ("X1", "repository_test", "const v = unused(mode, timeout);"),
        issue="run with settings timeout mode",
    )
    card, keys = _card(index, "U1")
    assert "U1.L3 const settings" in card and "U1.L2" not in keys
    assert keys["U1.L3"].at == ("U1", None)
    assert index.text("U1", keys["U1.L3"].span) == config.splitlines()[2]
    limit = len(card) + len(_card(index, "U2")[0])
    shown = list(_materials(index, limit))
    assert [k for k, _, _ in shown] == ["U2", "U1"]
    assert sum(len(t) for _, t, _ in shown) <= limit


def test_recover_an_action_from_outside_the_verified_pair_at_the_same_read():
    main = "const s=factory(1); const item=s.peek(); show(item);"
    support = "const s=factory(1); s.move();"
    index = catalog(
        ("U1", "direct_script", main),
        ("X1", "repository_test", main.replace("factory(1)", "factory(2)")),
        ("X2", "repository_test", "other(factoryName, peekValue, showName);"),
        ("X3", "repository_test", support),
        issue="factory peek show",
        prior=[
            {
                "A": "U1",
                "B": "X1",
                "source_relations": [],
                "context_differences": [
                    {"operation": "factory", "target": "peek", "ports": ["receiver"]}
                ],
            }
        ],
    )
    limit = sum(len(_card(index, k)[0]) for k in ("U1", "X1", "X3"))
    shown = list(_materials(index, limit))
    assert [k for k, _, _ in shown] == ["U1", "X1", "X3"]
    ids = {k: a for _, _, keys in shown for k, a in keys.items()}
    links = "\n".join(_links(index, {k for k, _, _ in shown}, ids))
    assert "X3.2" in links and "X1.1" in links
    assert "X2" not in links


def test_long_declaration_preserves_build_guard_dependencies_and_original_ids():
    source = (
        """//go:build integration
package tests

func TestWidget() {
    option := defaults("λ")
    alias := option
    ok := allowed()
    unused()
"""
        + "    // unrelated\n" * 200
        + """    if ok {
        state := open(alias)
        show(state)
    }
}
"""
    )
    index = catalog(
        ("U1", "repository_test", source),
        ("X1", "repository_test", "package tests\nfunc TestOther(){ show(open(3)) }"),
        path="/app/test.go",
        issue="open show",
    )
    shown = list(_materials(index, 550))
    assert [k for k, _, _ in shown] == ["U1", "X1"]
    _, body, ids = shown[0]
    assert "unused" not in body and "unrelated" not in body
    assert "go:build" in body and "if ok" in body and "allowed()" in body
    assert "option := defaults" in body and "alias := option" in body
    assert "U1.3" not in ids and "U1.4" in body and "U1.5" in body
    assert index.text("U1", ids["U1.4"].span) == "open(alias)"
    assert sum(len(t) for _, t, _ in shown) <= 550


def test_cropped_read_includes_the_actual_field_and_keeps_call_id():
    body = (
        "const record = collect();\n"
        + "// skip\n" * 150
        + "const token = record.token;"
    )
    index = catalog(
        ("U1", "repository_test", body),
        ("X1", "interface_projection", "type Record = { token: string };"),
        issue="collect record token",
    )
    [(host, source, keys), (other, _, _)] = _materials(index, 250)
    assert (host, other) == ("U1", "X1")
    assert "record.token" in source and "skip" not in source
    assert index.text(host, keys["U1.1"].span) == "collect()"
