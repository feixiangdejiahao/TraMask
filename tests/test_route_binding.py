"""Bind the displayed route to real parser occurrences in the live selector."""

from eviweave.behavior_paths import Uses
from eviweave.open_paths import request, resolve
from eviweave.path_selection import select
from tests.path_fixtures import call_sites, proposals
from tests.test_open_combinations import client
from tests.test_path_selection import USE


def test_requested_field_has_a_route_even_when_the_factory_is_not_named():
    from tests.test_role_materials import catalog

    index = catalog(
        (
            "U1",
            "repository_test",
            "const record = collect();\nconst token = record.phase;",
        ),
        ("X1", "interface_projection", "type Record = { phase: string };"),
        issue="Expose phase",
    )
    routes = {}
    text, _ = request(index, "Expose phase", [], routes=routes)
    assert "R1 U1.1 read record.phase" in text
    assert index.text("U1", routes["R1"].read) == "record.phase"


def test_field_coverage_precedes_repeated_setup_and_preserves_occurrences():
    from eviweave.observation_frontier import path_facts
    from tests.test_role_materials import catalog

    index = catalog(
        *[
            (f"U{i}", "repository_test", "const app=build(); app.launch();")
            for i in range(1, 9)
        ],
        ("U9", "repository_test", "const r = collect(1);\nconst token = r.phase;"),
        ("U10", "repository_test", "const r = collect(2);\nconst token = r.phase;"),
        issue="Expose phase",
    )
    text, anchors = request(index, "Expose phase", [])
    assert text.count("read app.launch()") == 1
    routes = {}
    lines = path_facts(index, anchors, limit=125, routes=routes)
    assert sum(len(line) + 1 for line in lines) <= 125
    assert {index.call(p.calls[-1]) for p in routes.values()} == {
        "collect(1)",
        "collect(2)",
    }
    for line in lines:
        key, occurrence = line.split()[:2]
        assert routes[key].calls == (anchors[occurrence].at,)


def test_route_and_role_must_exist_on_this_client():
    index = Uses(*client(), "encode", {})
    routes = {}
    text, anchors = request(index, "encode", [], routes=routes)
    assert "R1 U1.2" in text
    proposal = {
        "target": "U1.3",
        "source": "U2.3",
        "role": "arg0",
        "delta": {"before": "p", "after": "kit", "observer": "show result"},
        "route": "R1",
        "keep": "keep build",
        "control": "use p",
        "variant": "change encoding",
        "read": "show once",
    }
    edit, info = resolve(index, anchors, proposal, routes=routes)
    assert info["route"]["calls"] == routes["R1"].calls
    assert info["hypothesis"]["status"] == "unverified"
    assert index.joins_at(edit) == [("encode", "show", "arg0")]
    crossed, _ = resolve(index, anchors, dict(proposal, source="U2.2"), routes=routes)
    assert not index.joins_at(crossed)
    for fields in (
        {"route": "R404"},
        {"route": "R2"},
        {"role": "arg9"},
        {"target": "U1.4"},
    ):
        assert isinstance(
            resolve(index, anchors, {**proposal, **fields}, routes=routes), str
        )


def test_repeated_modes_cannot_prevent_binding_a_different_question():
    programs = [
        {
            "id": str(i),
            "name": "client",
            "kind": "direct_script",
            "path": "/app/a.ts",
            "text": t,
        }
        for i, t in enumerate(
            [
                'show(render("long",{tint:"ink", scale:1}));',
                *(f'render("other",{{tint:"ink{i}", scale:1}});' for i in range(15)),
                'render("other",{tint:"ink",scale:4});',
            ]
        )
    ]
    uses = [dict(p, label=f"X{i}" if i else "U1") for i, p in enumerate(programs)]
    workspace = {"indices": [0], "neighbors": list(range(1, len(uses))), "uses": uses}
    args = (
        workspace,
        programs,
        call_sites(programs),
        [],
        "render tint scale",
        [("/app/a.ts", b"export function render(){}")],
    )
    questions, study = [], {}
    original = select(
        *args,
        issues=[],
        observed={},
        study=study,
        prepare=lambda s, t: questions.append((s, t)),
    )
    assert len(original) == 10 and len(questions) == 1
    assert len(study["provisional"]) == 8

    def ask(s, t):
        assert (s, t) == questions[0]
        row = {
            "target": "U1.2",
            "source": "X1.1",
            "role": "arg1",
            "delta": {
                "before": '{tint:"ink", scale:1}',
                "after": '{tint:"plain"}',
                "observer": "render result",
            },
            "keep": "long",
            "control": "use both options",
            "variant": "change tint and omit scale",
            "read": "render result",
        }
        return {"selected": [row, row, dict(row, target="X1.1")]}

    bound = select(*args, issues=[], observed={}, ask=ask)
    assert len(bound) == 10
    assert bound[:2] == original[:2]
    assert [dict(r, rank=i) for i, r in enumerate(bound[3:8], 3)] == original[2:7]
    assert {r["path"]["slot"] for r in bound[:2]} == {"tint", "scale"}
    assert bound[2]["path"]["origin"] == "bound_contract"
    assert bound[8]["invalid"] == "duplicate intervention"
    assert "invalid" in bound[9]


def test_equivalent_positional_choices_keep_the_alternative_source():
    (row,) = proposals(USE, "build(2);", "build(3);", issue="render build")
    assert row["alternatives"] == [{"after": "3", "source": ("X2", 0)}]


def test_crop_and_bind_the_action_before_a_later_read():
    from tests.test_role_materials import catalog

    index = catalog(
        (
            "U1",
            "direct_script",
            "const x=build();\nx.configure(1);\n" + "//pad\n" * 200 + "show(x);",
        ),
        ("X1", "repository_test", "const x=build(2);"),
        issue="build show",
    )
    routes = {}
    text, anchors = request(index, "build show", [], limit=250, routes=routes)
    assert "U1.2" in anchors and "after U1.2" in text
    route = next(k for k, p in routes.items() if p.calls[-1] == ("U1", 2))
    row = {
        "target": "U1.2",
        "source": "X1.1",
        "role": "exit_read",
        "delta": {"before": "build()", "after": "build(2)", "observer": "show(x)"},
        "route": route,
        "keep": "use x",
        "control": "build()",
        "variant": "build(2)",
        "read": "show(x)",
    }
    edit, info = resolve(index, anchors, row, routes=routes)
    assert edit.window == (("U1", 0), ("U1", 1), ("U1", 2))
    assert info["route"]["calls"] == (("U1", 0), ("U1", 2))


def test_different_keyword_roles_are_unverified_and_cannot_lock_a_slot():
    from eviweave.path_selection import _partition

    host = "c = Channel(data=iter(['x']))\nlist(c.parse())\nprint(c.closed)"
    donor = (
        "c = Channel(id='bad')\ntry:\n    list(c.parse())\nexcept ValueError:\n    pass"
    )
    (row,) = proposals(host, donor, suffix="py")
    assert row["hypothesis"]["status"] == "unverified"
    assert row["hypothesis"]["condition"] in row["keep"]
    assert _partition([row]) == ([], [1])
