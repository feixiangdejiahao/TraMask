"""Regression examples for the observation-to-intervention search boundary."""

from dataclasses import replace

from eviweave.observation_search import JointConditions
from eviweave.path_selection import _experiment, select
from tests.path_fixtures import call_sites, proposals


def test_joint_cells_require_one_real_history_and_both_projections():
    from tests.test_consumption_interventions import clients

    index = clients("a=f(True,False)\nprint(a.x,a.y)", "b=f(False,True)\nprint(b.x)")
    table = JointConditions(index)
    at, source = ("U1", 0), ("X1", 0)
    table.observe(at, ("held",), True, "host", frozenset({"x", "y"}))
    for fields in ({"x"}, {"y"}):
        table.observe(source, ("held",), False, "other", frozenset(fields))

    def change(_):
        yield source, False, "donor"

    assert list(table.gaps(change)) == [("host", "donor")]
    table.observe(source, ("held",), False, "other", frozenset({"x", "y"}))
    assert not list(table.gaps(change))


def test_only_one_experiment_for_a_guard_and_a_shape_with_the_same_effect():
    header = "from pkg.policy import accept\n"
    host = header + "r=accept(True,False)\nprint(r)"
    peer = header + "r=accept(False,True)\nprint(r)"
    sources = [
        ("/app/pkg/policy.py", b"def accept(x,y):\n    return 2 if x and y else 0")
    ]
    rows = proposals(host, peer, suffix="py", sources=sources)
    assert len(rows) == 2
    [change] = [r for r in rows if r["path"]["edit"]["after"] == "True"]
    assert "guard_arguments" in change["path"]["requirements"]
    assert change["other_sources"][0]["generator"] == "joint_inputs"
    assert len(set(map(_experiment, rows))) == 2
    assert not proposals(
        header + "if False:\n    r=accept(True,False)\n    print(r)",
        peer,
        suffix="py",
        sources=sources,
    )


def test_source_and_model_share_identity_even_when_instructions_are_paraphrased():
    programs = [
        {
            "label": label,
            "id": label,
            "kind": "direct_script",
            "name": "script",
            "path": "/app/a.py",
            "text": text,
        }
        for label, text in [
            ("U1", "r=process(True,False)\nprint(r.value)"),
            ("X1", "process(False,True)"),
        ]
    ]
    ws = {"indices": [0], "neighbors": [1], "uses": programs}
    args = (
        ws,
        programs,
        call_sites(programs),
        [],
        "process",
        [("/app/a.py", b"def process(a,b):pass")],
    )
    row = {
        "target": "U1.1",
        "source": "X1.1",
        "role": "arg0",
        "keep": "Keep second flag.",
        "control": "Run baseline.",
        "variant": "Flip the first flag.",
        "read": "Read r.value.",
        "delta": {"before": "True", "after": "False", "observer": "r.value"},
    }

    def ask(system, text):
        assert "delta" in system
        return {
            "selected": [
                row,
                dict(row, variant="Disable input one."),
                dict(row, delta=dict(row["delta"], before="rue")),
            ]
        }

    rows = select(*args, issues=[], observed={}, ask=ask)
    assert [r["invalid"] for r in rows if "invalid" in r] == [
        "duplicate intervention",
        "duplicate intervention",
        "not a complete operand",
    ]
    assert len([r for r in rows if "invalid" not in r]) == 2


def test_distinct_continuations_and_event_history_are_not_same_call():
    from eviweave.joint_inputs import joint_inputs
    from tests.test_consumption_interventions import HOST, PEER, clients

    index = clients(HOST, PEER)
    edits = list(joint_inputs(index))
    assert len(edits) == 2
    paths = [index.reverse.bind(edit) for edit in edits]
    assert len({path.read for path in paths}) == 2
    assert all(
        index.text("U1", p.read) == e.delta.observer
        for p, e in zip(paths, edits, strict=True)
    )
    disconnected = replace(edits[0], consumer=edits[0].donor)
    assert not index.reverse.bind(disconnected)


def test_shared_routes_are_required_for_a_plain_parameter_transfer():
    from eviweave.operand_paths import operand_relations
    from tests.test_consumption_interventions import clients

    index = clients("v = build(1)\nr = render(v)\nprint(r.name)", "build(2)")
    index.request = {"build", "render"}

    def observations():
        return [e for _, group in operand_relations(index) for e in group]

    assert observations()
    # Rebuild from the same parsing and event facts, withholding all observations.
    other = clients("v = build(1)\nr = render(v)\nprint(r.name)", "build(2)")
    other.request = index.request
    other.routes = ()
    assert not [e for _, group in operand_relations(other) for e in group]


def test_joint_identity_distinguishes_outer_guards_and_bound_values():
    peer = "x=make()\nr=x.process(False,True)\nprint(r.value)"
    setup = "x=make()\nk={}\nx.reset(k)\nr=x.process(True,False)\nprint(r.value)\n"
    changed = proposals(
        setup.format(1) + setup.format(2), peer, issue="process", suffix="py"
    )
    assert len(changed) == 4
    branch = " if nested:\n  r=process(True,False)\n  print(r.value)\n"
    rows = proposals(
        "if first:\n" + branch + "else:\n" + branch,
        "process(False,True)",
        issue="process",
        suffix="py",
    )
    assert len(rows) == 4
    assert {v for r in rows for _, k, v in r["joint"]["guards"] if k == "first"} == {
        "true",
        "false",
    }


def test_uncited_unique_continuation_inherits_history_not_an_unrelated_read():
    programs = [
        {
            "id": label,
            "label": label,
            "kind": "direct_script",
            "name": "script",
            "path": "/app/client.py",
            "text": text,
        }
        for label, text in [
            ("U1", "x=make()\nx.reset(1)\nr=x.process(True,False)\nprint(r.value)"),
            ("X1", "x=make()\nr=x.process(False,True)\nprint(r.value)"),
        ]
    ]
    ws = {"indices": [0], "neighbors": [1], "uses": programs}
    row = {
        "target": "U1.3",
        "source": "X1.2",
        "role": "arg0",
        "keep": "Keep the same reset",
        "control": "Call process(True,False)",
        "variant": "Call process(False,False)",
        "read": "Read r.value",
        "delta": {"before": "True", "after": "False", "observer": "r.value"},
    }

    def ask(system, text):
        return {
            "selected": [
                row,
                dict(row, route="R1"),
                dict(
                    row,
                    route="R1",
                    read="Read r.unrelated",
                    delta=dict(row["delta"], observer="r.unrelated"),
                ),
            ]
        }

    rows = select(
        ws,
        programs,
        call_sites(programs),
        [],
        "process",
        [("/app/a.py", b"def process(a,b):pass")],
        issues=[],
        observed={},
        ask=ask,
    )
    assert [r["invalid"] for r in rows if "invalid" in r] == [
        "duplicate intervention"
    ] * 2
    [new] = [r for r in rows if r.get("generator") == "contract"]
    assert new["joint"]["basis"] == "proposed" and new["joint"]["read"] is None
    [combined] = [r for r in rows if r.get("other_sources")]
    assert len(combined["other_sources"]) == 1
    assert combined["joint"]["history"] == (("U1", 0), ("U1", 1))


def test_other_unchanged_operands_and_receiver_histories_cannot_close_a_cell():
    a = "r=process(True,False,1)\nprint(r.value)"
    b = "r=process(False,True,1)\nprint(r.value)"
    for sibling, n in [(2, 2), (1, 1)]:
        c = f"r=process(True,True,{sibling})\nprint(r.value)"
        assert len(proposals(a, b, c, issue="process", suffix="py")) == n
    a = "x=make()\nx.reset(1)\nv=x.build(1)\nr=render(v)\nprint(r.name)"
    b = a.replace("reset(1)", "reset(2)").replace("build(1)", "build(2)")
    assert proposals(a, b, issue="build render", suffix="py")
    assert not proposals(
        a, b.replace("reset(2)", "reset(1)"), issue="build render", suffix="py"
    )
    b = b.split("\nr=")[0]
    assert (
        len(
            proposals(
                a + "\n" + a.replace("reset(1)", "reset(2)"),
                b,
                issue="build render",
                suffix="py",
            )
        )
        == 2
    )


def test_model_and_static_proposals_share_complete_argument_and_projection_identity():
    def rank(a, b, *more, before, after, observer, role="arg0"):
        texts = (a, b, *more)
        programs = [
            {
                "id": str(i),
                "label": "U1" if not i else f"X{i}",
                "name": "user",
                "kind": "direct_script",
                "text": v,
                "path": "/app/a.py",
            }
            for i, v in enumerate(texts)
        ]
        ws = {"indices": [0], "neighbors": list(range(1, len(texts))), "uses": programs}

        def ask(system, text):
            return {
                "selected": [
                    {
                        "target": "U1.1",
                        "source": "X1.1",
                        "route": "R1",
                        "role": role,
                        "keep": "Keep other inputs",
                        "control": "Run baseline",
                        "variant": "Change only the first option",
                        "read": "Read the result",
                        "delta": {
                            "before": before,
                            "after": after,
                            "observer": observer,
                        },
                    }
                ]
            }

        rows = select(
            ws,
            programs,
            call_sites(programs),
            [],
            "process",
            [("/app/a.py", b"def process(a,b):pass")],
            issues=[],
            observed={},
            ask=ask,
        )
        return [row["invalid"] for row in rows if "invalid" in row]

    host = "r=process(True,False)\nprint(r.value)"
    peer = "r=process(False,True)\nprint(r.value)"
    for expr in ["(r.value)", "r . value"]:
        assert rank(host, peer, before="True", after="False", observer=expr) == [
            "duplicate intervention"
        ]
    assert rank(
        host.replace(".value", ""),
        peer,
        before="True",
        after="False",
        observer="process result",
    ) == ["duplicate intervention"]
    assert rank(
        host.replace("True,", "{'enabled':True},"),
        peer.replace("False,", "{'enabled':False},"),
        before="True",
        after="False",
        observer="r.value",
    ) == ["duplicate intervention"]
    assert rank(
        host,
        peer,
        host.replace("False", "True"),
        role="arg1",
        before="False",
        after="True",
        observer="r.value",
    ) == ["input and observation already covered"]


def test_complete_return_and_named_return_use_one_rank():
    from tests.test_whole_observation import HOST, OTHER

    programs = [
        {
            "label": label,
            "id": label,
            "kind": "direct_script",
            "name": "client",
            "path": "/app/a.ts",
            "text": text,
        }
        for label, text in [("U1", HOST), ("X1", OTHER)]
    ]
    ws = {"indices": [0], "neighbors": [1], "uses": programs}

    def ask(system, text):
        return {
            "selected": [
                {
                    "target": "U1.1",
                    "source": "X1.1",
                    "role": "arg1",
                    "keep": "Keep the first input",
                    "control": "Use the current tint",
                    "variant": "Use snow",
                    "read": "Entire return",
                    "delta": {
                        "before": '"ink"',
                        "after": '"snow"',
                        "observer": "render result",
                    },
                }
            ]
        }

    rows = select(
        ws,
        programs,
        call_sites(programs),
        [],
        "render tint style",
        [("/app/a.ts", b"function render(x,opt){}")],
        issues=[],
        observed={},
        ask=ask,
    )
    assert [r["invalid"] for r in rows if "invalid" in r] == ["duplicate intervention"]
