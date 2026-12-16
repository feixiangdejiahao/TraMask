"""Invariants for direct validation, bounded source projections and final delivery."""

from hashlib import sha256

from eviweave.condition_selection import _features, add_donors, choose
from eviweave.condition_sources import PROJECTION_BYTES, interfaces
from eviweave.context_material import _trace_locations
from eviweave.program_search import program_profile
from eviweave.validation_sessions import sessions


def program(key, text):
    return {
        "id": key,
        "kind": "direct_script",
        "text": text,
        "name": "sample",
        "path": key + ".py",
    }


def source(path, text):
    return {"path": path, "text": text, "sha256": sha256(text.encode()).hexdigest()}


def test_utf8_nested_expression_and_independent_sample_table():
    p = program(
        "one", "tag = '光'\nsamples = ['one', 'two']\nprint(render(widget(size=37)))"
    )
    features = _features(p, program_profile(p), set())
    assert ("input", "render", "arg0", "37") in features
    assert ("sample", "'two'") in features


def test_k_limits_both_orientations_and_reused_donors():
    programs = [program(str(i), f"print(replace({i}))") for i in range(7)]
    profiles = [program_profile(p) for p in programs]
    links = [{"a": a, "b": b} for a in range(7) for b in range(7) if a != b]
    first = choose(programs, profiles, links, [], "replace", budget=4)
    assert first == choose(programs, profiles, links[::-1], [], "replace", budget=4)
    assert (
        len(first)
        == len({b for a, b in first})
        == len({frozenset(p) for p in first})
        == 4
    )
    assert len(set().union(*first)) == 7
    assert choose(programs, profiles, links, [], "replace", budget=0) == []


def test_opaque_qualified_pair_and_prior_with_no_features():
    programs = [program("x", "pass"), program("y", "pass")]
    profiles = [program_profile(p) for p in programs]
    assert choose(programs, profiles, [{"a": 0, "b": 1}], [], "") == [(0, 1)]
    assert (
        choose(
            programs,
            profiles,
            [{"a": 0, "b": 1, "returned_consumer_only": True}],
            [],
            "",
        )
        == []
    )
    assert choose(programs, profiles, [], [{"A": "y", "B": "x", "rank": 1}], "") == [
        (1, 0)
    ]


def test_single_invocation_with_a_literal_fixture_and_a_matching_driver():
    command = """cat > /tmp/source.txt <<'INPUT'
界
INPUT
cat > /tmp/probe.py <<'PYTHON'
print(decode(open('/tmp/source.txt').read()))
PYTHON
python /tmp/probe.py"""
    unrelated = command.replace("open('/tmp/source.txt')", "open('/var/other.txt')")
    editor = """cat > update.py <<'END'
from pathlib import Path
Path('implementation.py').write_text('pass')
END
python update.py"""
    sources = {}
    calls = [
        command,
        command,
        unrelated,
        editor,
        command.replace("python /tmp/probe.py", "cat /tmp/probe.py"),
    ]
    (p,) = sessions([{"id": i, "command": c} for i, c in enumerate(calls)], sources, [])
    assert sources[p["source"]]["text"] == p["text"] == command
    assert p["execution_actions"] == [0] and not p["execution_refs"]
    assert p["ranges"] == [[0, len(command.encode())]]


def test_new_invocation_cannot_reintroduce_excluded_edit_program():
    programs = [program("a", "render()"), program("b", "render()")]
    row = dict(
        program("extra", "render()"), kind="validation_invocation", agent_eligible=True
    )
    links = []
    add_donors(programs, [{}, {}], links, [0], [row], "render", excluded={1})
    assert {(r["a"], r["b"]) for r in links} == {(0, 2), (2, 0)}


def test_projection_separates_submitted_versions_and_preserves_the_binding():
    host = program("a", "print(inspect_state(item))")
    code = "def inspect_state(x):\n    return x.name\n\n"
    code += "def large():\n    return '" + ("字" * (PROJECTION_BYTES // 3 - 14)) + "'\n"
    sources = {
        "old": source("/app/state.py", code + "# old"),
        "new": source("/app/state.py", code),
        "test": source("/app/tests/test_state.py", code),
    }
    submitted = {s["path"]: s["sha256"] for s in sources.values()}
    results = list(
        interfaces([host], [0], sources, submitted, "inspect_state and large", "", [])
    )
    assert len(results) == 1
    p = results[0]
    assert p["source"] == "new" and "def inspect_state" in p["text"]
    assert len(p["text"].encode()) <= PROJECTION_BYTES
    assert p["text"] == "\n".join(code.encode()[a:b].decode() for a, b in p["ranges"])


def test_last_remaining_position_does_not_break_second_source_pass():
    pair = [program("a", "print(render(value))"), program("b", "render('quoted')")]
    sources = {
        "edited": source("/app/core.py", "def render(value): return shorten(value)\n"),
        "stock": source("/app/adapter.py", "def render(value): return str(value)\n"),
    }
    submitted = {v["path"]: v["sha256"] for v in sources.values()}
    patch = "diff --git a/core.py b/core.py\n--- a/core.py\n+++ b/core.py\n@@ -0,0 +1 @@\n+def render(value): return shorten(value)\n"
    extra = list(interfaces(pair, [0], sources, submitted, "render", patch, []))
    assert [p["changed"] for p in extra] == [True, False]
    links = [{"a": 0, "b": 1}]
    profiles = [program_profile(p) for p in pair]
    add_donors(pair, profiles, links, {0}, extra, "render")
    assert choose(pair, profiles, links, [], "render", budget=2) == [(0, 3), (0, 2)]


def test_unknown_scope_does_not_imply_order_or_hide_the_other_side():
    sites = {
        "A": [{"api": "op", "scope": None}],
        "B": [
            {"api": "op", "scope": [None, 0, 4], "range": [0, 4], "possible_reads": []}
        ],
    }
    pair = {k: {"text": "op()"} for k in sites}
    assert list(_trace_locations(1, pair, sites)) == ["P1.B L1 op()"]


def test_bounded_interface_and_literal_invocation_survive_grounded_delivery():
    from eviweave.grounded_uses import uses

    middle = "def contrast(): return 35"
    code = "# context\n" * 350 + middle + "\n" + "# context\n" * 350
    pair = {
        "rank": 1,
        "A": dict(program("driver", code), kind="validation_invocation"),
        "B": dict(program("other", code), kind="interface_projection"),
    }
    assert len(code.encode()) <= PROJECTION_BYTES
    assert uses([pair], {}).count(middle) == 2


def test_shared_operand_and_prior_rank_do_not_earn_extra_coverage():
    programs = [program(str(i), f"render({n})") for i, n in enumerate([1, 1, 2])]
    profiles = [program_profile(p) for p in programs]
    links = [{"a": 0, "b": b} for b in [1, 2]]
    prior = [{"A": "0", "B": "1", "rank": 1}]
    assert choose(programs, profiles, links, prior, "render", budget=1) == [(0, 2)]
    features = _features(programs[0], profiles[0], {"render"})
    assert ("sample", "1") not in features
    assert ("input", "render", "arg0", "1") in features
    wrapper = dict(programs[0], kind="validation_invocation")
    assert _features(wrapper, profiles[0], {"render"}) == features
