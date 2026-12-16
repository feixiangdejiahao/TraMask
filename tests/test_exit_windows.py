"""Receiver identity, activation and post-read timing in recovered fragments."""

import pytest

from eviweave.behavior_paths import Uses
from eviweave.exit_windows import exit_windows
from tests.path_fixtures import call_sites


def windows(normal, guarded, path="example.py", kinds=("formal_test", "direct_script")):
    uses = [
        {"label": f"U{i + 1}", "text": source, "path": path, "kind": kinds[i]}
        for i, source in enumerate((normal, guarded))
    ]
    ws = {"indices": [0, 1], "uses": uses, "neighbors": []}
    index = Uses(ws, uses, call_sites(uses), [], "", {})
    return list(exit_windows(index))


NORMAL = """a = create("plain")
a.start(1)
out = list(a.step(7))
assert a.phase == "historical"
print(a.count, out.total)
a.finish()
print(a.later)
"""

GUARDED = """b = create("other")
b.start(1)
try:
    list(b.step(9))
except ValueError:
    print(b.count)
finally:
    b.finish()
"""


def test_transfer_only_missing_fields_before_caller_actions():
    (edit,) = windows(NORMAL, GUARDED)
    assert (edit.at[0], edit.donor[0]) == ("U2", "U1")
    assert edit.slot == "exit_read"
    assert edit.delta.before is None and edit.delta.after == "b.phase"
    assert dict(edit.requirements)["exit_fields"] == ["phase"]
    assert edit.observation.read_owner == "U1"
    lo, hi = edit.observation.read
    assert NORMAL[lo:hi] == "a.phase"
    assert 'create("plain")' in edit.control and "list(a.step(7))" in edit.control
    assert 'create("other")' in edit.variant and "list(b.step(9))" in edit.variant
    assert "b.start(1)" in edit.variant
    assert "a.phase" in edit.read and "b.phase" in edit.read
    assert "exception type" in edit.read and "caller cleanup" in edit.read
    assert "historical" not in repr(edit)


@pytest.mark.parametrize(
    "kinds",
    [
        ("formal_test", "source_declaration"),
        ("source_declaration", "direct_script"),
    ],
)
def test_a_declaration_does_not_exercise_either_row(kinds):
    assert not windows(NORMAL, GUARDED, kinds=kinds)


def test_saved_handle_is_activated_at_the_guarded_consumption():
    guarded = GUARDED.replace(
        "try:\n    list(b.step(9))", "h = b.step(9)\ntry:\n    list(h)"
    )
    (edit,) = windows(NORMAL, guarded)
    assert edit.variant.count("b.step(9)") == 1
    assert edit.variant.index("h = b.step(9)") < edit.variant.index("list(h)")


def test_read_after_cleanup_does_not_cover_read_at_exit():
    (edit,) = windows(NORMAL, GUARDED + "print(b.phase)\n")
    assert edit.delta.after == "b.phase"


@pytest.mark.parametrize(
    "guarded",
    [
        GUARDED.replace("b.count", "b.count, b.phase"),
        GUARDED.replace("create", "separate"),
        GUARDED.replace("b.start(1)", "b.start(2)"),
        GUARDED.replace("b.start(1)", "b = create(2)"),
        GUARDED.replace("try:", "if active:")
        .replace("except ValueError:", "elif other:")
        .split("finally:")[0],
    ],
)
def test_covered_or_unmatched_exits_do_not_license_a_transfer(guarded):
    assert not windows(NORMAL, guarded)


@pytest.mark.parametrize(
    "other",
    [
        "a.finish()\nprint(a.phase)",
        "a = create(2)\nprint(a.phase)",
        "a.phase = 0\nprint(a.phase)",
        "print(out.phase)",
        "print(create(1).phase)",
    ],
)
def test_later_or_unrelated_reads_are_not_immediate_receiver_observations(other):
    assert not windows(NORMAL.split("assert")[0] + other, GUARDED)


def test_original_iteration_in_a_comprehension_is_preserved():
    (edit,) = windows(
        NORMAL.replace("list(a.step(7))", "[f(x) for x in a.step(7)]"),
        GUARDED,
    )
    assert "[f(x) for x in a.step(7)]" in edit.control


def test_client_consumption_and_creation_within_try():
    (edit,) = windows(
        "a = create(1)\ncollect(a.step())\nprint(a.result)",
        "try:\n    b = create(2)\n    collect(b.step())\nexcept Problem:\n    pass",
    )
    assert "collect(a.step())" in edit.control
    assert "collect(b.step())" in edit.variant


def test_await_catch_and_receiver_aliases_are_preserved():
    (edit,) = windows(
        """async function f() {
            const obj = make(1), alias = obj;
            await alias.run();
            console.log(obj.status);
        }""",
        """async function g() {
            const active = make(2);
            try { await active.run(); } catch (err) { report(err); }
        }""",
        "usage.ts",
    )
    assert "await alias.run()" in edit.control
    assert "await active.run()" in edit.variant
    assert edit.delta.after == "active.status"
    assert dict(edit.requirements)["exit_fields"] == ["status"]


@pytest.mark.parametrize(
    "expr", ["list(enumerate(b.step(9)))", "list(map(str, b.step(9)))"]
)
def test_nested_consumption_enters_the_generator_before_reading_state(expr):
    class Stream:
        phase = "fresh"

        def step(self, n):
            self.phase = "entered"
            raise ValueError(n)
            yield n

    (edit,) = windows(NORMAL, GUARDED.replace("list(b.step(9))", expr))
    b = Stream()
    with pytest.raises(ValueError, match="9"):
        eval(edit.variant.splitlines()[1], {"b": b})
    assert b.phase == "entered"
    # The two enclosing consumers are recorded inside out.
    assert [k for label, k in edit.window if label == "U2"][-2:] == [3, 2]


@pytest.mark.parametrize(
    "use", ["await h", "drain(mode, h)", "for x in h:\n        sink(x)"]
)
def test_saved_handle_keeps_its_actual_use_across_the_guard(use):
    guard = GUARDED.replace(
        "try:\n    list(b.step(9))", f"h = b.step(9)\ntry:\n    {use}"
    )
    (edit,) = windows(NORMAL, guard)
    assert "h = b.step(9)" in edit.variant
    assert use in edit.variant


@pytest.mark.parametrize(
    "tail",
    [
        "    print(b.phase)\nexcept ValueError:\n    pass",
        "except ValueError:\n    pass\nfinally:\n    cleanup(b)\nprint(b.phase)",
        "except ValueError:\n    if condition:\n        print(b.phase)",
        "except ValueError:\n    print(b.phase)\nexcept TypeError:\n    pass",
        "finally:\n    b.close()\n    print(b.phase)",
    ],
)
def test_success_branch_or_post_cleanup_read_cannot_cover_exception(tail):
    guard = GUARDED.split("except")[0] + tail
    (edit,) = windows(NORMAL, guard)
    assert "b.phase" in edit.delta.after


def test_each_handler_reads_the_field_before_cleanup():
    guard = (
        GUARDED.split("except")[0]
        + """except ValueError:
    print(b.phase)
except TypeError:
    print(b.phase, b.count)"""
    )
    (edit,) = windows(NORMAL, guard)
    assert edit.delta.after == "b.count"
    lo, hi = edit.observation.read
    assert NORMAL[lo:hi] == "a.count"


def test_short_circuited_read_cannot_cover_a_handler_or_supply_a_donor():
    guard = GUARDED.replace("print(b.count)", "assert False and b.count")
    (edit,) = windows(NORMAL, guard)
    assert dict(edit.requirements)["exit_fields"] == ["phase", "count"]
    donor = NORMAL.split("assert")[0] + "assert (False and a.count) == a.phase"
    (edit,) = windows(donor, guard)
    assert dict(edit.requirements)["exit_fields"] == ["phase"]
    lo, hi = edit.observation.read
    assert donor[lo:hi] == "a.phase"


def test_saved_async_handle_in_javascript_is_awaited_once():
    (edit,) = windows(
        "async function run() { const a = new Session(); await a.step(); log(a.phase); }",
        "async function run() { const b = new Session(); const h = b.step(); try { await h; } catch (e) {} }",
        "example.ts",
    )
    assert edit.variant.count("b.step()") == 1
    assert "const h = b.step()" in edit.variant
    assert "await h" in edit.variant


def test_previous_operation_keeps_activation_and_straight_line_scope():
    normal = NORMAL.replace("a.start(1)", "list(a.start(1))")
    guarded = GUARDED.replace("b.start(1)", "list(b.start(1))")
    (edit,) = windows(normal, guarded)
    assert "list(a.start(1))" in edit.control
    assert "list(b.start(1))" in edit.variant
    assert not windows(
        normal, guarded.replace("list(b.start(1))", "if flag:\n    list(b.start(1))")
    )


def test_an_observation_of_a_saved_result_can_also_read_the_receiver():
    donor = NORMAL.split("assert")[0] + "print(out, a.phase)"
    (edit,) = windows(donor, GUARDED)
    assert edit.delta.after == "b.phase"
    assert "print(" not in edit.control


def test_all_saved_steps_and_first_handler_line_survive_comments():
    guard = GUARDED.replace(
        "try:\n    list(b.step(9))",
        """h = b.step(9)
it = enumerate(h)
try:
    # activate the saved adapter
    list(it)""",
    )
    (edit,) = windows(NORMAL, guard)
    assert (
        edit.variant.index("h = b.step(9)")
        < edit.variant.index("it = enumerate(h)")
        < edit.variant.index("list(it)")
    )


def test_deferred_and_conditional_reads_cannot_justify_a_donor():
    for post in ("lambda: a.phase", "if_false and a.phase", "[a.phase for x in parts]"):
        assert not windows(NORMAL.split("assert")[0] + post, GUARDED)


def test_rejoining_a_handler_without_an_intervening_action_preserves_the_read():
    guard = (
        GUARDED.split("except")[0]
        + 'except ValueError:\n    print("observed")\nprint(b.phase, b.count)'
    )
    assert not windows(NORMAL, guard)
    assert windows(NORMAL, guard.replace('print("observed")', "finish(b)"))
    assert windows(NORMAL, guard.replace('print("observed")', "return"))


STREAM = """def sample():
    data = b"abcdef"
    def source():
        for i in range(0, len(data), 2):
            yield data[i:i+2]
    job = build(1, chunks=wrapper(source()))
    result = list(job.run())
    assert len(result) == 1
    assert job.finished
"""
INLINE = """def test_inline():
    job = build(1, data=(b"oops"))
    with guard():
        list(job.run())
"""


def test_transfer_protected_literal_into_captured_generator_with_live_reads():
    (edit,) = windows(STREAM, INLINE)
    assert (edit.at[0], edit.donor[0]) == ("U1", "U2")
    assert "chunks=wrapper(source())" in edit.keep
    assert "list(job.run())" in edit.read and "job.finished" in edit.read
    assert "exception" in edit.read and "before any cleanup" in edit.read
    assert edit.delta.before == 'b"abcdef"' and edit.delta.after == 'b"oops"'
    lo, hi = edit.delta.span
    assert STREAM[lo:hi] == edit.delta.before


@pytest.mark.parametrize(
    "normal,guard",
    [
        (STREAM, INLINE.replace('b"oops"', '"oops"')),
        (STREAM, INLINE.replace("oops", "abcdef")),
        (STREAM, INLINE.replace("build(1", "build(2")),
        (STREAM, INLINE.replace("list(", "next(")),
        (STREAM, INLINE.replace("job.run", "job.skip")),
        (STREAM.replace("yield data", "yield other"), INLINE),
        (STREAM.replace("def source():", "def source(data=None):"), INLINE),
        (STREAM.replace("result =", "data = b'other'\n    result ="), INLINE),
        (STREAM.replace("assert job.finished", "job.finish()"), INLINE),
    ],
)
def test_skip_unrelated_or_ambiguous_input_routes(normal, guard):
    assert not windows(normal, guard)


def test_stream_read_runs_the_saved_handle_even_when_the_peer_renames_its_receiver():
    host = STREAM.replace(
        "result = list(job.run())", "it = job.run()\n    result = list(it)"
    )
    (edit,) = windows(host, INLINE.replace("job", "other"))
    assert edit.read.index("it = job.run()") < edit.read.index("list(it)")
    assert edit.read.count("job.run()") == 1
    assert "job.finished" in edit.read
    assert "other.finished" not in edit.read


def test_replacing_the_literal_preserves_lazy_delivery_and_exposes_both_exits():
    class Job:
        def __init__(self, _, chunks):
            self.chunks = chunks
            self.seen = []
            self.finished = False
            jobs.append(self)

        def run(self):
            for chunk in self.chunks:
                self.seen.append(chunk)
                if chunk == b"ps":
                    raise ValueError("bad record")
            self.finished = True
            yield b"".join(self.seen)

    jobs = []
    scope = {"wrapper": iter, "build": Job}
    (edit,) = windows(STREAM, INLINE)
    lo, hi = edit.delta.span
    exec(STREAM, scope)  # noqa: S102 - fixed local iterator fixture
    scope["sample"]()
    assert jobs[0].finished and jobs[0].seen == [b"ab", b"cd", b"ef"]
    exec(STREAM[:lo] + edit.delta.after + STREAM[hi:], scope)  # noqa: S102 - same fixture with the transferred literal
    with pytest.raises(ValueError, match="bad record"):
        scope["sample"]()
    assert not jobs[1].finished and jobs[1].seen == [b"oo", b"ps"]


def test_context_manager_preserves_a_local_normal_lifetime():
    from textwrap import indent

    enclosed = "with context():\n" + indent(NORMAL, "    ")
    (edit,) = windows(enclosed, GUARDED)
    assert edit.delta.after == "b.phase" and "a.phase" in edit.read
