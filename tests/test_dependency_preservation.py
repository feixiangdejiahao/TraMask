"""Keep the source, live interval and observation of a proposed transfer together."""

import pytest

from tests.path_fixtures import proposals
from tests.test_consumption import analyze
from tests.test_observed_fields import fields


@pytest.mark.parametrize(
    "path,source",
    [
        (
            "use.py",
            "p=build(1)\nsaved=p\np*=0\nr=render(p)\nprint(r.name)\nconsume(saved)",
        ),
        (
            "use.ts",
            "let p=build(1);const saved=p;p++;const r=render(p);print(r.name);consume(saved);",
        ),
    ],
)
def test_update_breaks_the_whole_value_edge_but_preserves_a_prior_copy(path, source):
    index, _ = analyze(source, path)
    producer = index.by_api["build"][0][1]
    updated = index.events[index.by_api["render"][0]]
    assert updated["sources"]["arg0"] == [producer]
    assert "arg0" not in updated["direct"]
    assert index.events[index.by_api["consume"][0]]["direct"]["arg0"] == producer
    assert not proposals(source, "build(2)", issue="render", suffix=path.split(".")[1])


def test_block_local_alias_expires_and_an_outer_alias_survives_shadowing():
    assert fields("""
        const t={age:7}; const x=decode(1);
        {const t=x; print(t.first);}
        print(t.age, x.last);
    """) == ("x.first", "x.last")
    assert fields("""
        const x=decode(1); const t=x;
        {const t=other(); print(t.age);}
        print(t.last);
    """) == ("x.last",)


def test_repeated_call_preserves_state_actions_before_the_changed_use():
    host = """
        const d=open(); d.read(1); d.reset(); d.add(42);
        const r=d.read(1); print(r.val);
    """
    donor = "const d=open();const z=d.read(2);print(z.val);"
    (row,) = proposals(host, donor, issue="read")
    assert [p["api"] for p in row["path"]["window"]] == ["read", "reset", "add"]
    assert (
        row["keep"].index("d.read(1)")
        < row["keep"].index("d.reset()")
        < row["keep"].index("d.add(42)")
    )
    assert "second operation" not in row["control"] + row["variant"]


HOST = "const p=build(1);const m=convert(p);const r=render(m);print(r.name);"


def test_independent_occurrence_in_host_cannot_hide_an_external_donor():
    (row,) = proposals(HOST + " build(2);", "build(2);", issue="render")
    assert row["donor"] == "X1"
    assert [p["api"] for p in row["path"]["window"]] == ["convert", "render"]


def test_witness_after_reset_cannot_cover_the_original_consumption_path():
    start = "const p=build(2);const m=convert(p);"
    assert proposals(
        HOST, start + "m.reset();const q=render(m);print(q.name);", issue="render"
    )
    assert not proposals(
        HOST, start + "const q=render(m);print(q.name);", issue="render"
    )
    assert not proposals(
        HOST.replace("const r", "m.reset();const r"), "build(2);", issue="render"
    )


@pytest.mark.parametrize("action", ["m.tag=0;", "const copy=m;copy[0]=0;"])
def test_store_to_a_live_object_invalidates_both_host_and_coverage(action):
    start = "const p=build(2);const m=convert(p);"
    assert not proposals(
        HOST.replace("const r", action + "const r"), "build(2);", issue="render"
    )
    assert proposals(
        HOST, start + action + "const q=render(m);print(q.name);", issue="render"
    )


def test_region_alternatives_are_paired_within_their_original_use():
    host = 'const r=inspect("outer(fast mark raw)");print(r.value);'
    repeated = 'inspect("inner(fast mark end)");'
    pair = repeated + 'inspect("inner(mark end)");'
    (row,) = proposals(host, repeated, pair)
    assert row["donor"] == "X2"
    assert "outer(mark end)" in row["variant"]
