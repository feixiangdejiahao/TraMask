"""Run the instrumented probe wrappers for real, without any benchmark input."""

import json
import subprocess
import sys

from eviweave.combination_guidance import writer_input
from eviweave.path_trace import MARKER, REENTRY, WITNESS, assess, instrument
from eviweave.probe import parse_graft_observations, wrap_stage3_atomic_test


def wrapped(body, filename):
    probe = wrap_stage3_atomic_test(
        instrument({"imports": "", "body": body}, filename),
        slot_dest=filename,
        slot_cmd="node" if filename.endswith(".js") else "pytest",
        check_submission=True,
    )
    assert probe["ok"], probe
    return probe["code"]


def observations(log):
    tables = parse_graft_observations(log)
    assert list(tables) == ["graft"]
    (event,) = tables["graft"]["events"]
    return {r["input"]: r for r in event["value"]["rows"]}


def test_python_snapshot_precedes_consumption_and_same_read_is_allowed():
    body = """
rows = []
owners = [[1], [2]]
for label, queue in zip(('original', 'transferred'), owners):
    seen = ewPoint(label, 'input', None, queue)
    result = seen.pop() > 0
    rows.append({'input':label, 'phase':'observed', 'value':ewPoint(label, 'read', None, result)})
return {'rows':rows}
"""
    code = wrapped(body, "test.py") + "\ntest_eviweave_oracle_pilot()"
    log = subprocess.check_output([sys.executable, "-c", code], text=True)
    rows = observations(log)
    assert rows["original"]["value"] is rows["transferred"]["value"] is True
    trace = assess(log, rows, gated=False)
    assert trace["strength"] == "ordered"
    assert [p["fact"] for p in trace["points"]] == [[1], True, [2], True]
    assert (
        "no_input_contrast"
        in assess(log.replace("[2]", "[1]"), rows, gated=False)["issues"]
    )


def test_node_async_transition_requires_stable_receiver_and_callback_entry():
    body = """
const rows = [];
for (const label of ['original', 'transferred']) {
  const target = { applied: false };
  if (label === 'transferred') {
    ewPoint(label, 'before', target, target.applied);
    await Promise.resolve().then(() => target.applied = true);
    ewPoint(label, 'after', target, target.applied);
  }
  function apply(fn) { return fn(target.applied); }
  ewPoint(label, 'input', target, target.applied);
  const value = apply(x => {
    ewPoint(label, 'entry', target, x);
    return ewPoint(label, 'read', target, !x);
  });
  rows.push({input:label,phase:'observed',value});
}
return {rows};
"""
    log = subprocess.check_output(["node", "-e", wrapped(body, "test.js")], text=True)
    rows = observations(log)
    assert assess(log, rows, gated=True)["strength"] == "owner"
    for before, after, issue in [
        ('"after",2,true', '"after",2,false', "no_transition"),
        ('"entry",2', '"entry",3', "owner_changed"),
        ('"entry",2', '"stop",2', "stopped"),
        ('"entry",2', '"read",2', "incomplete_order"),
    ]:
        trace = assess(log.replace(before, after), rows, gated=True)
        assert (
            trace["strength"] == "partial" and f"transferred:{issue}" in trace["issues"]
        )


def test_throw_can_be_the_read_but_setup_cannot_establish_reach():
    log = "\n".join(
        MARKER + json.dumps(point)
        for point in (
            ["original", "input", 102, 1],
            ["original", "read", 102, 1],
            ["transferred", "input", 103, 0],
            ["transferred", "throw", 103, "ZeroDivisionError"],
        )
    )
    rows = {"original": {"phase": "observed"}, "transferred": {"phase": "operation"}}
    trace = assess(log, rows, gated=False)
    assert trace["strength"] == "owner"
    assert assess(log.replace("102", "201"), rows, gated=False) == trace
    assert assess(log.replace("102", "103"), rows, gated=False)["strength"] == "partial"
    assert assess(log + MARKER + "[", rows, gated=False)["strength"] == "partial"
    rows["transferred"]["phase"] = "setup"
    assert "transferred:setup" in assess(log, rows, gated=False)["issues"]


def test_third_source_independent_of_donor_and_gated_instruction():
    uses = [
        {
            "path": f"{label}.ts",
            "name": "example",
            "label": label,
            "text": f"{label}();",
        }
        for label in ["U1", "D1", "X1"]
    ]
    comparison = {
        "host": "U1",
        "donor": "D1",
        "support": "X1",
        "path": {"origin": "bound_reentry"},
        "keep": "queue",
        "control": "act",
        "variant": "settle then act",
        "read": "old state",
    }
    system, user = writer_input(uses, comparison, "test.ts", "jest", witness=True)
    assert system == WITNESS and REENTRY in user
    assert "B D1.ts example [D1]\nD1();" in user
    assert "C X1.ts example [X1]\nX1();" in user
    comparison["support"] = "D1"
    _, user = writer_input(uses, comparison, "test.ts", "jest", witness=True)
    assert user.count("D1();") == 1 and "X1();" not in user


def test_one_row_author_cannot_misassign_observations_or_skip_after_failure():
    from eviweave.path_trace import instrument_rows

    for filename, runner, body in [
        (
            "test.py",
            "pytest",
            """
def observe(changed, point):
    class Channel(list): pass
    queue = Channel([changed])
    value = point("input", queue, queue.pop())
    if not value:
        raise ValueError("closed")
    return point("read", queue, len(queue))
""",
        ),
        (
            "test.js",
            "node",
            """
async function observe(changed, point) {
    const queue = [changed];
    const value = point("input", queue, queue.pop());
    if (!value) throw new Error("closed");
    return point("read", queue, queue.length);
}
""",
        ),
    ]:
        program = instrument_rows({"imports": "", "body": body}, filename)
        probe = wrap_stage3_atomic_test(
            program, slot_dest=filename, slot_cmd=runner, check_submission=True
        )
        assert probe["ok"], probe
        cmd = (
            [sys.executable, "-c", probe["code"] + "\ntest_eviweave_oracle_pilot()"]
            if runner == "pytest"
            else ["node", "-e", probe["code"]]
        )
        log = subprocess.check_output(cmd, text=True)
        rows = observations(log)
        assert (
            rows["original"]["phase"] == "operation"
            and "closed" in rows["original"]["error"]
        )
        assert rows["transferred"] == {
            "input": "transferred",
            "phase": "observed",
            "value": 0,
        }
        trace = assess(log, rows, gated=False)
        assert [point["stage"] for point in trace["points"]] == [
            "input",
            "throw",
            "input",
            "read",
        ]
        assert trace["strength"] == "owner", trace
