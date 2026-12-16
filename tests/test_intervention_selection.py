"""Run the public selector on real parsed code and frozen model choices."""

from experiments.behavioral_masking.ecgc_20261215.observation_gaps import (
    selection_input,
)
from experiments.behavioral_masking.ecgc_20261215.selection import select
from tests.path_fixtures import call_sites, proposals


def test_move_a_binding_to_the_later_consumer_only():
    base = 'x = open_row({"width": 4})\ny = x.apply({"color": "red"})\nprint(y.data)'
    donor = 'open_row({"width": 7})'

    def choices(host):
        return [
            r
            for r in proposals(host, donor, suffix="py", issue="open_row apply")
            if r["path"]["slot"] == "arg0.width"
        ]

    (r,) = choices(base)
    assert r["path"]["edit"]["after"] == '{"width": 7, "color": "red"}'
    assert r["path"]["decision"]["operation"] == "apply"
    assert "open_row" in r["keep"] and "open_row" in r["variant"]
    assert not choices(base.replace("x.apply", "other.apply"))
    assert not choices(base.replace('{"color"', '{"width": 7, "color"'))


def pool():
    sources = [
        "const n = build(1); const out = render(n); print(out.name);",
        "build(2);",
    ]
    programs = [
        dict(id=str(i), path="a.ts", name="unit", kind="direct_script", text=s)
        for i, s in enumerate(sources)
    ]
    ws = dict(
        indices=[0],
        neighbors=[1],
        ports="",
        excerpts=[sources[1]],
        uses=[
            dict(p, label=name) for p, name in zip(programs, ["U1", "X1"], strict=True)
        ],
    )
    ws["uses"].append(
        dict(
            label="D1",
            name="guard",
            kind="implementation_change",
            path="a.ts",
            text="if (mode) render(value);",
        )
    )
    return ws, programs, call_sites(programs)


def test_exact_choices_and_invalid_ranks_are_bound_once():
    ws, p, sites = pool()

    def review(idx, bindings, offers):
        text = selection_input("render", ws, idx, bindings, {}, offers)
        assert "G1 U1 + X1" in text and offers[0]["variant"] in text
        return dict(
            selected=[
                {"choose": "G1"},
                {"choose": "G1"},
                {"choose": "G2"},
                {"choose": "G1", "variant": "replace"},
                dict(
                    host="U1",
                    donor="D1",
                    target="const out = render(n)",
                    source="if (mode)",
                    keep="n",
                    control="mode off",
                    variant="mode on",
                    read="return value",
                ),
            ]
        )

    rows = select(
        ws, p, sites, [], "render", (), None, issues=[], observed={}, review=review
    )
    assert rows[0]["path"]["origin"] == "program"
    assert [r["rank"] for r in rows if "invalid" in r] == [2, 3, 4]
    assert rows[-1]["path"]["at"]["api"] == "render" and rows[-1]["citations"]["source"]


def test_separate_a_redundant_input_and_follow_effect_into_an_observer():
    host = """const spec = make({size:4});
    const target = open();
    put(target, spec({size:8}));
    print(read(target, spec));"""
    donor = "make({size:4, rate:2});"
    choices = proposals(host, donor, issue="make spec")
    edits = [c for c in choices if c["path"]["slot"] == "field rate"]
    (edit,) = edits
    assert "rate:2" in edit["keep"] and "rate:2" in edit["control"]
    assert "read(target, spec)" in edit["read"]
    assert edit["path"]["edit"]["after"] == "{size:8}"
    unrelated = "const s=make({dummy:4,other:2}); print(s({dummy:3}));"
    assert any(
        c["path"]["slot"] == "field rate"
        for c in proposals(host, donor, unrelated, issue="make spec")
    )
    assert not any(
        c["path"]["slot"].startswith("field ")
        for c in proposals(host, 'make({first:"m", last:"n"})', issue="make spec")
    )
    assert not proposals(
        host.replace("print(read(target, spec));", ""), donor, issue="make spec"
    )


def test_late_changes_distinguish_values_and_ignore_unobserved_contexts():
    def edit(x, y, extra=""):
        host = (
            'obj = prepare({"mode": '
            + x
            + '})\nr = obj.update({"color": 4})\nprint(r.data)'
        )
        donor = 'prepare({"mode": ' + y + "})" + extra
        return [
            r
            for r in proposals(host, donor, suffix="py", issue="prepare update")
            if r["path"]["slot"] == "arg0.mode"
        ]

    assert not edit('"a"', "'a'")
    assert not edit("1", "1.0")
    assert edit("True", "False")
    assert edit("1", "-1")
    assert edit("1", "2", '\nprepare({"mode":1}, 7).update({"mode":2,"color":4})')


def test_explicit_and_free_choice_cannot_charge_the_same_experiment_twice():
    ws, p, sites = pool()

    def review(idx, bindings, offers):
        return dict(
            selected=[
                {"choose": "G1"},
                dict(offers[0], target="build(1)", source="build(2)"),
            ]
        )

    a, b = select(
        ws, p, sites, [], "render", (), None, issues=[], observed={}, review=review
    )
    assert a["candidate"] == "G1" and b == {
        "rank": 2,
        "invalid": "duplicate instruction",
    }
