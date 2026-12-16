"""Exercise the actual parser and citation boundary used for contract questions."""

from eviweave.open_paths import request, resolve
from tests.test_role_materials import catalog


def test_cropped_forwarder_keeps_its_distinct_guard_and_operand_sources():
    impl = (
        "def forward(x):\n    return feed(x)\n"
        + "# unrelated\n" * 200
        + """
def decode(msg):
    (
        field,
        flag
    ) = msg.groups()
    payload = parse(field)
    allow = check(flag)
    if allow:
        return consume(payload or None)
"""
    )
    issue = "consume check parse"
    index = catalog(
        ("U1", "direct_script", "p = feed('s')\nprint(p)"),
        ("X1", "source_declaration", impl),
        issue=issue,
        path="example.py",
    )
    prompt, anchors = request(index, issue, [], limit=1000)
    assert "unrelated" not in prompt
    assert "field,\n        flag" in prompt
    assert {"X1.1", "X1.3", "X1.4", "X1.5"} <= anchors.keys()
    assert "X1.5 branch(4)=true | arg0 via 3" in prompt
    assert index.text("X1", anchors["X1.5"].span) == "consume(payload or None)"


def test_role_is_bound_to_operand_and_later_consumer_even_on_one_line():
    index = catalog(
        ("U1", "direct_script", 'let x=create("λ"); x.configure(3); inspect(x);'),
        ("X1", "repository_test", 'let x=create("λ"); x.configure(4);'),
        issue="inspect create",
    )
    routes = {}
    _, anchors = request(index, "inspect create", [], routes=routes)
    row = {
        "target": "U1.2",
        "source": "X1.2",
        "role": "arg0",
        "delta": {"before": "3", "after": "4", "observer": "inspect(x)"},
        "keep": "Use the existing instance.",
        "control": "Configure with 3.",
        "variant": "Configure with 4.",
        "read": "Record inspect(x).",
    }
    route = next(key for key, p in routes.items() if p.calls[-1] == ("U1", 2))
    bound, meta = resolve(index, anchors, dict(row, route=route), routes=routes)
    assert bound.consumer == ("U1", 2)
    assert index.text("U1", bound.delta.span) == "3"
    assert "configure at L1 byte column 21" in bound.keep
    assert "inspect at L1 byte column 37" in bound.keep
    assert meta["hypothesis"]["binding"] == "route"
    free, info = resolve(index, anchors, row, routes=routes)
    assert free.consumer is None and not free.window
    assert info["hypothesis"]["binding"] == "client"
    assert info["hypothesis"]["status"] == "unverified"


def test_projection_after_a_state_change_keeps_the_read_not_a_constructor_consumer():
    index = catalog(
        ("U1", "direct_script", "s = create()\ns.start()\nprint(s.token)"),
        ("X1", "repository_test", "s = create()\ns.start()\nprint(s.extra)"),
        issue="create start",
        path="example.py",
    )
    routes = {}
    _, anchors = request(index, "create start", [], routes=routes)
    row = {
        "target": "U1.2",
        "source": "X1.3",
        "role": "read",
        "delta": {"before": None, "after": "s.extra", "observer": "s.extra"},
        "route": next(
            key for key, p in routes.items() if index.text("U1", p.read) == "s.token"
        ),
        "keep": "Use one object per row.",
        "control": "Read token.",
        "variant": "Read token and extra.",
        "read": "Read on the live object after start.",
    }
    edit, info = resolve(index, anchors, row, routes=routes)
    assert edit.kind == "observation"
    assert edit.window == (("U1", 0), ("U1", 1))
    assert edit.consumer is None
    assert index.text("U1", info["route"]["read"]) == "s.token"


def test_author_receives_occurrence_coordinates_in_utf8():
    from eviweave.combination_guidance import writer_input

    uses = [
        {"label": "U1", "name": "runner", "path": "run.py", "text": 'x = "λ"; send(1)'},
        {"label": "D1", "name": "source", "path": "api.py", "text": "if n > 1:"},
    ]
    row = {
        "host": "U1",
        "donor": "D1",
        "keep": "setup",
        "control": "1",
        "variant": "2",
        "read": "result",
        "occurrences": {"target": "U1.1", "source": "D1.1"},
        "citations": {"target": (10, 17), "source": (0, 9)},
    }
    _, text = writer_input(uses, row, "test.py", "pytest")
    assert "target U1.1 L1 byte column 11 | send(1)" in text
    assert "source D1.1 L1 byte column 1 | if n > 1:" in text


def test_slicing_retains_earlier_exits_at_the_selected_call_only():
    from eviweave.open_paths import _card, _excerpt

    code = """def run(x):
    if x.disabled:
        return quiet(x)
    def other():
        if x.off:
            raise Unrelated()
    if x.active:
        return send(x)
    if x.later:
        return done()
"""
    index = catalog(("U1", "direct_script", code), issue="send", path="client.py")
    _, calls = _card(index, "U1")
    focus = {k: a for k, a in calls.items() if index.text("U1", a.span) == "send(x)"}
    assert len(focus) == 1
    text, _ = _excerpt(index, "U1", focus, None)
    assert "if x.disabled:" in text and "return quiet(x)" in text
    assert "if x.active:" in text and "send(x)" in text
    assert "Unrelated" not in text and "x.later" not in text


def test_comparison_always_exposes_a_distinct_fragment():
    from eviweave.observation_frontier import path_facts
    from eviweave.open_paths import _card

    index = catalog(
        (
            "U1",
            "direct_script",
            "const a = get(1); show(a.name); const b = get(2); show(b.name);",
        ),
        ("X1", "repository_test", "const b = get(2); show(b.name);"),
        issue="get name",
    )
    ids = {k: a for label in index.uses for k, a in _card(index, label)[1].items()}
    rendered = "\n".join(path_facts(index, ids))
    assert "U1.1 vs X1.1" in rendered
    assert " vs U1." not in rendered
