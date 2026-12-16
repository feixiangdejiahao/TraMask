"""Run frozen paths through the actual two-row native wrappers, without a model."""

import subprocess
import sys

import pytest

from eviweave.combination_guidance import writer_input
from eviweave.path_trace import assess_delivery, instrument_rows, trace_requirements
from eviweave.probe import (
    parse_graft_observations,
    select_probe_event,
    wrap_stage3_atomic_test,
)
from tests.path_fixtures import proposals

NORMAL = """def source():
    yield '2'
    yield '3'
owner = Channel(data=source())
out = list(owner.parse())
print(owner.closed)
owner.close()
"""
GUARDED = """owner = Channel(data='bad')
try:
    list(owner.parse())
except ValueError:
    pass
finally:
    owner.close()
"""

STREAM = """
class Channel:
    def __init__(self, data):
        self.data = data
        self.closed = False
    def parse(self):
        for v in self.data:
            yield int(v)
    def close(self):
        self.closed = True

def observe(changed, point):
    payload = ['2', 'bad' if changed else '3']
    def source():
        yield from point.items(owner, payload)
    owner = Channel(data=source())
    point('input', owner, payload)
    def consume():
        return list(point.items(owner, point.invoke(owner, 'parse'), 'returned'))
    try:
        try:
            point.run('operation', owner, consume)
        except ValueError as exc:
            point.run('surviving', owner, lambda: owner.closed)
            raise
        return point.run('read', owner, lambda: owner.closed)
    finally:
        point.run('cleanup', owner, owner.close)
"""


@pytest.fixture(scope="module")
def selected():
    rows = proposals(NORMAL, GUARDED, suffix="py")
    return next(row for row in rows if row["path"]["slot"] == "exit_read")


def test_exit_requires_a_live_receiver_read_after_consumption(selected):
    joint = selected["joint"]
    lo, hi = joint["read"]
    assert joint["read_owner"] == "U1" and NORMAL[lo:hi] == "owner.closed"
    assert selected["path"]["requirements"]["exit_fields"] == ["closed"]
    dead = NORMAL.replace("print(owner.closed)", "assert False and owner.closed")
    assert not any(
        row["path"]["slot"] == "exit_read"
        for row in proposals(dead, GUARDED, suffix="py")
    )


def execute(body, filename="test.py", required=None):
    py = filename.endswith(".py")
    probe = wrap_stage3_atomic_test(
        instrument_rows({"imports": "", "body": body}, filename, required),
        slot_dest=filename,
        slot_cmd="pytest" if py else "node",
        check_submission=True,
    )
    assert probe["ok"], probe
    cmd = (
        [sys.executable, "-c", probe["code"] + "\ntest_eviweave_oracle_pilot()"]
        if py
        else ["node", "-e", probe["code"]]
    )
    log = subprocess.check_output(cmd, text=True)
    event, status, _ = select_probe_event(
        {
            "arms": parse_graft_observations(log),
            "status": "completed",
            "returncode": 0,
        }
    )
    return log, status, event


def test_selector_to_native_execution_preserves_equal_reads_and_exception_source(
    selected,
):
    uses = [
        {"label": label, "path": "stream.py", "name": "use", "text": code}
        for label, code in [("U1", NORMAL), ("X1", GUARDED)]
    ]
    system, prompt = writer_input(uses, selected, "test.py", "pytest", witness=True)
    assert "point.run" in system and "point.items" in prompt and "vary item 2" in prompt
    assert 'point.invoke(owner, "parse"' in prompt
    required = trace_requirements(selected["path"])
    log, status, event = execute(STREAM, required=required)
    trace = assess_delivery(log, status, event, required)
    assert trace["reached"] and trace["observation_only"], trace
    assert [row["value"] for row in event["value"]["rows"]] == [False, False]
    items = [p for p in trace["points"] if p["stage"] == "consumed"]
    assert [(p["ordinal"], p["fact"]) for p in items] == [
        (1, "2"),
        (2, "3"),
        (1, "2"),
        (2, "bad"),
    ]
    (origin,) = [p["fact"] for p in trace["points"] if p["stage"] == "operation.error"]
    assert origin["operation"] == "parse" and "ValueError" in origin["error"]
    assert not assess_delivery(log, "timeout", event, required)["reached"]
    event["value"]["rows"][1]["value"] = True
    assert (
        "transferred:snapshot_mismatch"
        in assess_delivery(log, status, event, required)["issues"]
    )


@pytest.mark.parametrize(
    "before,after,reason",
    [
        ("point.invoke(owner, 'parse')", "owner.parse()", "transferred:wrong_method"),
        (
            "return list(point.items",
            "return next(point.items",
            "transferred:insufficient_consumed",
        ),
        (
            "for v in self.data:",
            "for v in list(self.data):",
            "transferred:prefix_not_returned",
        ),
        (
            "yield from point.items(owner, payload)",
            "yield from point.items(owner, ['2','3'])",
            "unchanged_consumed_item",
        ),
        ("'bad' if changed", "'other' if changed", "wrong_variant_item"),
        ("['2',", "['5' if changed else '2',", "changed_prefix"),
        ("['2',", "['5',", "wrong_prefix"),
        ("'surviving', owner", "'surviving', Channel([])", "transferred:owner_changed"),
        ("'surviving', owner", "'surviving', None", "untracked_owner"),
        (
            "point.run('surviving'",
            "point.run('cleanup', owner, owner.close)\n            point.run('surviving'",
            "transferred:read_after_cleanup",
        ),
        (
            "point.run('cleanup', owner, owner.close)",
            "owner.close()",
            "transferred:cleanup_unconfirmed",
        ),
        (
            "self.closed = True",
            "raise ValueError('closing')",
            "transferred:cleanup.error",
        ),
        (
            "lambda: owner.closed",
            "lambda: owner.missing",
            "transferred:surviving.error",
        ),
        ("lambda: owner.closed", "lambda: False", "transferred:unread_exit_fields"),
        (
            "            raise\n",
            "            raise ValueError(str(exc))\n",
            "transferred:wrong_exception_source",
        ),
    ],
)
def test_successful_process_can_miss_selected_window(selected, before, after, reason):
    required = trace_requirements(selected["path"])
    log, status, event = execute(STREAM.replace(before, after), required=required)
    assert status == "ok"
    trace = assess_delivery(log, status, event, required)
    assert not trace["reached"] and reason in trace["issues"], trace


CALLBACK = """
async function observe(changed, point) {
    const owner = {ready: false};
    if (changed) {
        point("before", owner, owner.ready);
        await Promise.resolve().then(() => owner.ready = true);
        point("after", owner, owner.ready);
    }
    function trigger(cb) { return cb(owner.ready); }
    point("input", owner, owner.ready);
    return await point.run("operation", owner, () => trigger(arg =>
        point.run("callback", owner, async () => {
            point("entry", owner, arg);
            point.run("read", owner, () => owner.ready);
            await Promise.resolve();
        })
    ));
}
"""


def test_async_callback_entry_and_snapshot_must_be_followed_by_completion():
    required = trace_requirements(
        {
            "origin": "bound_reentry",
            "decision": {
                "operation": "trigger",
                "exit": "observation",
                "subject": ["U1", 0],
            },
        }
    )
    trace = assess_delivery(*execute(CALLBACK, "row.js"), required)
    assert trace["reached"], trace
    pending = CALLBACK.replace("return cb(", "cb(").replace(
        "await Promise.resolve();", "await new Promise(() => {});"
    )
    trace = assess_delivery(*execute(pending, "row.js"), required)
    assert not trace["reached"] and "transferred:callback_incomplete" in trace["issues"]
    assert [p["fact"] for p in trace["points"] if p["stage"] == "read"] == [False, True]


def test_a_semantic_proposal_can_reach_without_deciding_the_contract():
    body = """
async def observe(changed, point):
    arg = 5 if changed else 4
    async def count():
        return int(arg > 0)
    point('input', None, arg)
    value = await point.run('operation', None, lambda: point.call(None, count))
    return point.run('read', None, lambda: value)
"""
    required = trace_requirements(
        {
            "origin": "bound_contract",
            "decision": {"operation": "count", "exit": "observation", "subject": None},
        }
    )
    trace = assess_delivery(*execute(body), required)
    assert trace["strength"] == "ordered"
    assert trace["reached"] and trace["observation_only"]
    unbound = body.replace("lambda: point.call(None, count)", "count")
    assert (
        "original:wrong_function"
        in assess_delivery(*execute(unbound), required)["issues"]
    )
    bare = unbound.replace("await point.run('operation', None, count)", "await count()")
    assert not assess_delivery(*execute(bare), required)["reached"]


def test_batch_reach_counts_missed_and_unwritten_positions(tmp_path, selected):
    from eviweave.artifacts import read_json, write_json
    from experiments.behavioral_masking.ecgc_joint_20261216.author_reach import collect
    from experiments.behavioral_masking.ecgc_order_20261216.replay_missing import (
        identity,
        location,
    )

    wave = tmp_path / "wave"
    jobs = []
    for rank, body in enumerate(
        (STREAM, STREAM.replace("return list(", "return next("), None), 1
    ):
        row = {
            "rank": rank,
            "rep": 1,
            "arms": [f"J{rank}_"],
            "requirements": trace_requirements(selected["path"]),
        }
        job = {"row": row, "sid": "stream", "group": "paths"}
        jobs.append(job)
        directory = location(wave, job)
        write_json(
            directory / "trial.json",
            {"ok": bool(body), "reason": "" if body else "empty_body"},
        )
        write_json(directory / "http.json", {"status": None})
        if body:
            runs = {}
            for side in ("D0", "D"):
                log, status, event = execute(body, required=row["requirements"])
                output = directory / side
                output.write_text(log)
                runs[side] = {
                    "output": str(output),
                    "status": status,
                    "native_ok": True,
                    "event": event,
                }
            write_json(
                directory
                / "run"
                / "stream"
                / f"P{rank}"
                / "1"
                / identity(row)
                / "observation.json",
                runs,
            )
    write_json(wave / "batch.json", jobs)
    collect(tmp_path / "report", wave, events=True)
    summary = read_json(tmp_path / "report" / "summary.json")
    assert (summary["total"], summary["process_ok"], summary["reached"]) == (3, 2, 1)
    assert summary["process_ok_unconfirmed"] == 1
    assert summary["observation_only"]


def test_only_errors_from_the_selected_method_count_as_exceptional_exits():
    required = trace_requirements(
        {
            "origin": "program",
            "at": {"receiver": 0},
            "slot": "exit_read",
            "decision": {
                "operation": "step",
                "subject": ["U1", 0],
                "exit": "normal_or_exception_before_cleanup",
            },
        }
    )
    body = """
class Channel:
    def step(self, arg):
        raise ValueError(arg)

def observe(changed, point):
    owner = Channel()
    value = point("input", owner, 1 + changed)
    try:
        point.run("operation", owner, lambda: point.invoke(owner, "step", value))
    except Exception:
        point.run("read", owner, lambda: False)
        raise
"""
    confirmed = assess_delivery(*execute(body), required)
    assert confirmed["reached"]
    assert sum(p["stage"] == "surviving" for p in confirmed["points"]) == 2
    for wrong in (
        body.replace('"step", value', '"step"'),
        body.replace("raise ValueError(arg)", "return arg").replace(
            '"step", value)', '"step", value) / 0'
        ),
    ):
        trace = assess_delivery(*execute(wrong), required)
        assert (
            not trace["reached"]
            and "transferred:wrong_exception_source" in trace["issues"]
        )


def test_node_distinguishes_async_method_error_from_later_throw():
    required = trace_requirements(
        {
            "origin": "program",
            "at": {"receiver": 0},
            "decision": {
                "operation": "next",
                "subject": ["U1", 0],
                "exit": "normal_or_exception_before_cleanup",
            },
        }
    )
    body = """
async function observe(changed, point) {
    const owner = {async next() { throw new Error("failed"); }};
    point("input", owner, 1 + changed);
    try {
        await point.run("operation", owner, async () => {
            await point.invoke(owner, "next");
            throw new Error("failed");
        });
    } catch (e) {
        point.run("read", owner, () => false);
        throw e;
    }
}
"""
    assert assess_delivery(*execute(body, "row.js"), required)["reached"]
    wrong = body.replace('throw new Error("failed");', "return;", 1)
    trace = assess_delivery(*execute(wrong, "row.js"), required)
    assert (
        not trace["reached"] and "transferred:wrong_exception_source" in trace["issues"]
    )


@pytest.mark.parametrize(
    "filename,body",
    [
        (
            "test.py",
            """
def count(n):
    return n + 1

def observe(changed, point):
    n = point("input", None, 3)
    v = point.run("operation", None, lambda: point.call(None, count, n))
    return point.run("read", None, lambda: {"extra":v} if changed else {"value":v})
""",
        ),
        (
            "row.js",
            """
function count(n) { return n + 1; }
async function observe(changed, point) {
    const n = point("input", null, 3);
    const v = point.run("operation", null, () => point.call(null, count, n));
    return point.run("read", null, () => changed ? {"extra":v} : {"value":v});
}
""",
        ),
    ],
)
def test_unchanged_input_projection_needs_a_new_key_and_named_call(filename, body):
    required = trace_requirements(
        {
            "origin": "bound_contract",
            "slot": "read",
            "decision": {
                "operation": "pkg.count",
                "subject": None,
                "exit": "observation",
            },
        }
    )
    assert assess_delivery(*execute(body, filename), required)["reached"]
    missing = body.replace('"extra"', '"value"')
    assert (
        "missing_new_field"
        in assess_delivery(*execute(missing, filename), required)["issues"]
    )
    changed = body.replace(", 3)", ", 3 + changed)")
    assert (
        "changed_projection_input"
        in assess_delivery(*execute(changed, filename), required)["issues"]
    )
    for wrong in (
        body.replace("count", "another"),
        body.replace("point.call(None, count, n)", "n+1").replace(
            "point.call(null, count, n)", "n+1"
        ),
    ):
        assert (
            "transferred:wrong_function"
            in assess_delivery(*execute(wrong, filename), required)["issues"]
        )


def test_full_exhaustion_is_distinct_from_pulling_the_expected_number(selected):
    required = dict(trace_requirements(selected["path"]), exhaust=True)
    confirmed = assess_delivery(*execute(STREAM, required=required), required)
    assert confirmed["reached"]
    assert [
        p["label"] for p in confirmed["points"] if p["stage"] == "returned.done"
    ] == ["original"]
    partial = STREAM.replace(
        "return list(point.items", "return take_two(point.items"
    ).replace(
        "def consume():",
        "def take_two(it): return next(it), next(it)\n    def consume():",
    )
    assert (
        "original:not_exhausted"
        in assess_delivery(*execute(partial, required=required), required)["issues"]
    )
    extra = STREAM.replace("else '3']", "else '3', '4']")
    assert (
        "original:extra_consumed"
        in assess_delivery(*execute(extra, required=required), required)["issues"]
    )


def test_unfixed_chunks_need_a_pull_without_assuming_the_first_chunk_changes(selected):
    from eviweave.path_trace import trace_instructions

    path = dict(selected["path"], requirements={"min_consumed": 1, "exhaust": True})
    assert "item 0" not in trace_instructions(path)
    body = STREAM.replace(
        "point('input', owner, payload)", "point('input', owner, owner.closed)"
    )
    required = trace_requirements(path)
    assert assess_delivery(*execute(body, required=required), required)["reached"]
    bare = STREAM.replace(
        "yield from point.items(owner, payload)", "yield from payload"
    )
    trace = assess_delivery(*execute(bare, required=required), required)
    assert not trace["reached"] and "original:insufficient_consumed" in trace["issues"]


def test_unread_payload_difference_cannot_prove_a_change(selected):
    path = dict(selected["path"], requirements={"min_consumed": 1, "exhaust": True})
    body = STREAM.replace("yield int(v)", "yield int(v)\n            return")
    required = trace_requirements(path)
    trace = assess_delivery(*execute(body, required=required), required)
    assert not trace["reached"] and "no_input_contrast" in trace["issues"]


def test_constructor_binding_requires_a_real_new_call_even_for_dual_use_functions():
    from eviweave.path_trace import trace_instructions

    def selected_path(expression):
        host = f"const ch = {expression}; console.log(ch.value);"
        idea = {
            "host": "U1",
            "donor": "X1",
            "target": expression,
            "source": expression.replace("(1)", "(2)"),
            "keep": "Use Channel",
            "control": "Pass 1",
            "variant": "Pass 2",
            "read": "ch.value",
        }
        (row,) = proposals(host, host.replace("(1)", "(2)"), ideas=[idea])
        return row["path"]

    path = selected_path("new Channel(1)")
    plain = selected_path("Channel(1)")
    assert "construct" not in plain["at"]
    assert "point.construct(owner, Channel" in trace_instructions(path)
    assert "point.call(" not in trace_instructions(path)
    required = trace_requirements(path)
    body = """
class Channel { constructor(n) { this.value = n; } }
async function observe(changed, point) {
    const n = point("input", null, changed ? 2 : 1);
    const ch = point.run("operation", null, () => point.construct(null, Channel, n));
    return point.run("read", null, () => ch.value);
}
"""
    log, status, event = execute(body, "row.js")
    assert assess_delivery(log, status, event, required)["reached"]
    assert [row["value"] for row in event["value"]["rows"]] == [1, 2]
    assert not assess_delivery(log, status, event, trace_requirements(plain))["reached"]
    call = body.replace("point.construct", "point.call")
    dual = call.replace(
        "class Channel { constructor(n) { this.value = n; } }",
        "function Channel(n) { return {value: n}; }",
    )
    assert assess_delivery(*execute(dual, "row.js"), trace_requirements(plain))[
        "reached"
    ]
    for wrong in (
        call,
        dual,
        body.replace("Channel, n", "undefined, n"),
        body.replace("Channel, n", "class Different {}, n"),
        body.replace("point.construct(null, Channel, n)", "new Channel(n)"),
    ):
        trace = assess_delivery(*execute(wrong, "row.js"), required)
        assert (
            not trace["reached"] and "transferred:wrong_constructor" in trace["issues"]
        )
        if wrong == call:
            errors = [
                p["fact"] for p in trace["points"] if p["stage"] == "operation.error"
            ]
            assert len(errors) == 2 and all(not e["from_target"] for e in errors)
