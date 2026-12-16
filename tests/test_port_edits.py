"""Replay source-derived operation sites, not hand-authored feature maps."""

import hashlib

from eviweave.operation_contexts import operation_sites
from eviweave.port_edits import rank_port_edits
from eviweave.program_search import program_profile


def select(a, *others, issue="Support \x60read\x60.", suffix="tsx", budget=10):
    programs = []
    profiles = []
    for i, text in enumerate((a, *others)):
        digest = hashlib.sha256(text.encode()).hexdigest()
        item = {
            "id": digest,
            "text": text,
            "source": digest,
            "path": f"/app/demo{i}.{suffix}",
            "sha256": digest,
            "ranges": [[0, len(text.encode())]],
            "parts": [],
            "name": "example",
            "agent_eligible": i == 0,
        }
        programs.append(item)
        profiles.append(
            operation_sites(program_profile(item, collect_material_facts=True))
        )
    pairs = [{"a": 0, "b": i} for i in range(1, len(programs))]
    return rank_port_edits(programs, profiles, pairs, issue, "", budget=budget)


def test_nested_field_transfers_one_value_and_preserves_the_actual_read():
    a = 'const label="状态";\nconst r=read({o:{level:2},size:8}); report(r.total);'
    b = "read({o:{level:7},size:8});"
    (row,) = select(a, b, issue="Read total when level changes.")
    first, last = row["host_span"]
    effect = (
        a.encode()[:first] + b.encode()[slice(*row["donor_span"])] + a.encode()[last:]
    )
    assert effect.decode() == a.replace("level:2", "level:7")
    assert a.encode()[slice(*row["read_span"])] == b"r.total"
    assert row["read_basis"] == "direct"
    assert (row["rank"], row["a"], row["b"]) == (1, 0, 1)


def test_absence_only_follows_from_a_closed_record():
    a = "const r=read({debug:true,limit:3}); report(r.value);"
    (row,) = select(a, "read({limit:3});")
    assert row["port"] == "arg0.debug"
    assert "Omit only" in row["variant"]
    assert not select(a, "read({...options,limit:3});")
    assert not select(a, "read({debug:true,limit:3});")


def test_add_one_named_option_to_a_complementary_host():
    (row,) = select(
        "const r=read({limit:3}); report(r.value);",
        "read({debug:true});",
        issue="Enable debug output.",
    )
    assert row["port"] == "insert.debug"
    assert "debug:true" in row["variant"]
    assert "limit:3" in row["keep"]


def test_symbolic_join_needs_an_arity_witness_and_bound_operands():
    a = "const out=obj.find(has(tag(x))); log(out);"
    b = "obj.find(has(tag));"
    unrelated = "obj.find(has(other));"
    assert not select(a, unrelated)
    (row,) = select(a, b)
    assert row["port"] == "arg0"
    rows = select(a, b, "obj.find(has(flag), has(item));", unrelated)
    assert {r["port"] for r in rows} == {"append", "arg0"}
    assert all(r["b"] == 1 for r in rows)
    assert "same invocation" in rows[0]["variant"]


def test_same_receiver_later_read_can_witness_a_joint_state():
    a = 'store.add("a")\nout=store.read()\nprint(out.total)'
    b = 'other.add("b")'
    rows = select(a, b, suffix="py")
    assert rows[0]["read_basis"] == "receiver"
    assert rows[0]["port"] == "repeat.arg0"
    assert "out.total" in rows[0]["read"]
    assert not select(a.replace("store.read()", "other.read()"), b, suffix="py")


def test_do_not_rewrite_comparison_expectation_or_lose_same_slot_identity():
    assert not select("assert answer == read(3)", "read(4)", suffix="py")
    assert not select("const out=read(1); log(out);", "read(1,2);")
    assert not select('const out=read("hi"); log(out);', "read('hi');")


def test_truncated_ranking_is_deterministic_and_directed():
    args = ("const out=read(1); log(out);", *(f"read({i});" for i in range(2, 20)))
    rows = select(*args)
    assert [r["rank"] for r in rows] == list(range(1, 11))
    assert {r["a"] for r in rows} == {0}
    assert select(*args, budget=3) == rows[:3]


def test_delayed_public_setup_change_preserves_the_observed_instance():
    a = "configure({verbose:true, color:false});\nconst view=makeView();\nconst stats=view.snapshot();\nlog(stats.total);"
    b = "configure({color:false});"
    issue = "Support \x60configure\x60, \x60snapshot\x60 returns a total."
    (row,) = select(a, b, issue=issue)
    assert row["read_basis"] == "sequence"
    assert a.encode()[slice(*row["observed_call"])] == b"view.snapshot()"
    assert "verbose" in row["variant"] and "Omit only" in row["variant"]
    assert "stats.total" in row["read"]
    assert not select(a, b, issue="Only report the total.")


def test_no_consumer_without_a_read_or_unbound_alias_proposal():
    assert not select("execute(3);", "execute(9);")
    assert not select(
        'const config={label:"x"}; const s=read(config); log(s);',
        'read({label:"y"});',
    )
