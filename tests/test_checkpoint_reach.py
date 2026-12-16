"""A selected early read must cross the real progress boundary on the live owner."""

from eviweave.interventions import decision
from eviweave.observation_windows import callback_windows
from eviweave.path_trace import assess_delivery, trace_instructions, trace_requirements
from tests.test_observation_windows import observe
from tests.test_pair_guidance import uses
from tests.test_path_reach import execute


def measured(path, body, filename="row.py"):
    required = trace_requirements(path)
    output = execute(body, filename, required)
    assert output[1] == "ok"
    return assess_delivery(*output, required)


PYTHON = """
class Job:
    def begin(self):
        self.busy = True
        self.hits = 0

    def finish(self):
        self.busy = False

    @property
    def notice(self):
        self.hits += 1
        return self.hits

def observe(changed, point):
    work = Job()
    point("input", work, 0)
    point.run("operation", work, lambda: point.invoke(work, "begin"))
    def snapshot():
        r = {"first": work.busy}
        if changed:
            r["early"] = work.notice
        work.finish()
        r["late"] = (work.busy, work.notice)
        return r
    return point.run("read", work, snapshot)
"""


def test_direct_read_is_tapped_once_and_only_on_the_live_object():
    (row,) = observe()
    path = row["path"]
    assert "owner.notice" in trace_instructions(path)
    result = measured(path, PYTHON)
    assert result["reached"], result
    values = [p["fact"] for p in result["points"] if p["stage"] == "read"]
    assert values == [
        {"first": True, "late": [False, 1]},
        {"first": True, "early": 1, "late": [False, 2]},
    ]

    for before, after, issue in [
        ("work, 0)", "work, int(changed))", "changed_projection_input"),
        ("work.finish()", "work.busy = False", "original:wrong_progress"),
        ("work.finish()", "other = Job(); other.finish()", "original:owner_changed"),
        (
            'r["early"] = work.notice',
            'r["early"] = 1',
            "transferred:wrong_observation_window",
        ),
        (
            "work.busy, work.notice",
            "False, work.notice",
            "original:missing_checkpoint_marker",
        ),
    ]:
        trace = measured(path, PYTHON.replace(before, after))
        assert not trace["reached"] and issue in trace["issues"], trace


JS = """
async function observe(changed, point) {
    const obj = {
        begin() { this.busy = true; this.value = 0; },
        get notice() { return this.value; },
        async advance(n) { await Promise.resolve(); this.value += n; this.busy = false; }
    };
    point("input", obj, 0);
    point.run("operation", obj, () => point.invoke(obj, "begin"));
    return await point.run("read", obj, async () => {
        await Promise.resolve();
        const r = {before: obj.busy};
        if (changed) r.early = obj.notice;
        await obj.advance(3);
        r.late = [obj.busy, obj.notice];
        return r;
    });
}
"""


def test_actual_node_wait_and_method_completion_precede_late_read():
    pre = "const it = open(); it.begin(); await Promise.resolve(); "
    post = "await it.advance(3); print(it.busy);"
    (row,) = observe(
        pre + "print(it.busy); " + post,
        pre + post.replace("it.busy", "it.busy, it.notice"),
        "ts",
    )
    path = row["path"]
    trace = measured(path, JS, "row.js")
    assert trace["reached"], trace
    assert trace["points"][-1]["fact"] == {
        "before": True,
        "early": 0,
        "late": [False, 3],
    }
    for body in [
        JS.replace("await obj.advance", "obj.advance"),
        JS.replace("advance(3)", "advance(4)"),
        JS.replace("if (changed) r.early = obj.notice;", "").replace(
            "r.late =", "if (changed) r.early = obj.notice; r.late ="
        ),
    ]:
        assert not measured(path, body, "row.js")["reached"]


def test_callbacks_must_retain_the_late_snapshot_and_second_action():
    index = uses()
    (edit,) = callback_windows(index)
    path = dict(index.path(edit, "program"), decision=decision(index, edit))
    code = """
async function observe(changed, point) {
    const events = [];
    const bus = {start(n) { events.push(n); }, stop() { events.push("done"); }};
    point("input", bus, 5);
    point.run("operation", bus, () => point.invoke(bus, "start", 5));
    return point.run("read", bus, () => {
        const r = {};
        if (changed) r.early = point("window.sample", bus, events.slice());
        bus.stop();
        r.late = point("window.sample", bus, events.slice());
        return r;
    });
}
"""
    trace = measured(path, code, "row.js")
    assert trace["reached"], trace
    for body in [
        code.replace("bus.stop();", ""),
        code.replace(
            'r.late = point("window.sample", bus, events.slice());', "r.late = [];"
        ),
    ]:
        assert not measured(path, body, "row.js")["reached"]


def test_checkpoint_values_cannot_be_discarded_or_replaced():
    (row,) = observe()
    for body in [
        PYTHON.replace('r["late"] =', "unused ="),
        PYTHON.replace(
            'r["early"] = work.notice', 'unused = work.notice; r["early"] = 9'
        ),
        PYTHON.replace('r["early"] =', 'r["other"] ='),
    ]:
        assert not measured(row["path"], body)["reached"]


def test_runtime_member_check_uses_the_actual_collection_at_the_call():
    from tests.test_state_interactions import PY_SOURCE

    path = {
        "origin": "program",
        "at": {"receiver": 0},
        "decision": {
            "operation": "contents",
            "subject": ("U1", 0),
            "exit": "observation",
        },
        "requirements": {
            "member_ordered": True,
            "member_field": "ports",
            "member_values": [["a"], ["a", "b"]],
        },
    }
    body = (
        PY_SOURCE
        + """
def observe(changed, point):
    reg = Register()
    reg.mark("a")
    if changed:
        reg.mark("b")
    point("input", reg, tuple(reg.ports))
    result = point.run("operation", reg, lambda: point.invoke(reg, "contents"))
    return point.run("read", reg, lambda: result)
"""
    )
    assert measured(path, body)["reached"]
    for code in [body.replace('"b"', '"c"'), body.replace('"a"', '"c"')]:
        assert "transferred:wrong_member_state" in measured(path, code)["issues"]


def test_default_export_uses_actual_imported_binding_not_internal_name():
    path = {
        "origin": "program",
        "at": {"construct": True, "local_callee": "Client"},
        "decision": {
            "operation": "./lib.default",
            "subject": None,
            "exit": "observation",
        },
    }
    body = """
const Client = class Internal { constructor(v) { this.value = v; } };
const Other = class Internal {};
async function observe(changed, point) {
    point("input", null, changed ? 2 : 1);
    const x = point.run("operation", null, () => point.construct(null, Client, changed ? 2 : 1));
    return point.run("read", null, () => x.value);
}
"""
    assert "point.construct(owner, Client," in trace_instructions(path)
    assert measured(path, body, "row.js")["reached"]
    assert not measured(path, body.replace("null, Client", "null, Other"), "row.js")[
        "reached"
    ]


def test_prepared_object_and_direct_result_must_reach_the_consumer():
    from eviweave.joint_inputs import joint_inputs
    from tests.test_consumption_interventions import HOST, PEER, clients

    index = clients(HOST, PEER)
    edit = next(iter(joint_inputs(index)))
    path = dict(index.path(edit, "program"), decision=decision(index, edit))
    body = """
class Source:
    def start(self, count):
        self.count = count

def process(o, strict):
    return [getattr(o, "count", 0), strict]

class Row:
    def __init__(self, value):
        self.data = value

def finish(data):
    return Row(data[0])

def observe(changed, point):
    obj = Source()
    point.prepare(obj, "start", 5)
    point("input", obj, not changed)
    def work():
        result = point.call(obj, process, obj, strict=not changed)
        return point.consume(None, finish, result)
    out = point.run("operation", obj, work)
    return point.run("read", obj, lambda: out.data)
"""
    assert measured(path, body)["reached"]
    for source, issue in [
        (
            body.replace("Row(data[0])", "data[0]").replace("out.data", "out"),
            "unread_result",
        ),
        (body.replace("process, obj", "process, Source()"), "wrong_prepared_owner"),
        (
            body.replace('    point.prepare(obj, "start", 5)', ""),
            "wrong_prepared_owner",
        ),
        (body.replace("finish, result)", "finish, list(result))"), "wrong_consumer"),
        (
            body.replace("point.consume(None, finish, result)", "result[0]"),
            "wrong_consumer",
        ),
    ]:
        assert "transferred:" + issue in measured(path, source)["issues"]
    js = """
function process(o, strict) { return [o.count, strict]; }
function finish(data) { return {data: data[0]}; }
async function observe(changed, point) {
    const obj = {start(n) {this.count = n;}};
    point.prepare(obj, "start", 5);
    point("input", obj, !changed);
    const out = point.run("operation", obj, () => {
        const result = point.call(obj, process, obj, !changed);
        return point.consume(null, finish, result);
    });
    return point.run("read", obj, () => out.data);
}
"""
    assert measured(path, js, "row.js")["reached"]
    assert not measured(
        path, js.replace("finish, result", "finish, [...result]"), "row.js"
    )["reached"]


def test_omission_requires_absent_argument_and_reading_the_captured_variable():
    from eviweave.path_selection import _partition
    from tests.path_fixtures import proposals
    from tests.test_observation_search import HOST, PEER

    (row,) = proposals(HOST, PEER)
    assert _partition([row]) == ([row], [])
    body = """
async function observe(changed, point) {
    let count = 0;
    const machine = {run(opt) {count += opt ? 1 : 2;}};
    const args = changed ? [] : [{wait: true}];
    point("input", machine, args);
    await point.run("operation", machine, () => point.invoke(machine, "run", ...args));
    return point.run("read", machine, () => count);
}
"""
    path = row["path"]
    assert measured(path, body, "row.js")["reached"]
    for wrong in [
        body.replace("changed ? []", "changed ? [undefined]"),
        body.replace("changed ? []", "changed ? [{wait: false}]"),
        body.replace("() => count", "() => 1"),
    ]:
        assert not measured(path, wrong, "row.js")["reached"]


def test_continuation_on_the_same_instance_retains_the_initial_and_final_snapshots():
    at = {
        "use": "U1",
        "call": 1,
        "receiver": 0,
        "direct": {"receiver": 0},
        "api": "dump",
    }
    end = {
        "use": "U1",
        "call": 2,
        "receiver": 0,
        "direct": {"receiver": 0, "arg0": 1},
        "api": "load",
    }
    path = {
        "origin": "program",
        "kind": "state",
        "at": at,
        "window": [at, end],
        "decision": {
            "operation": "dump",
            "subject": ["U1", 0],
            "consumed_at": ["U1", 1],
            "exit": "observation",
        },
        "requirements": {
            "member_ordered": True,
            "member_field": "names",
            "member_values": [["x"], ["x", "y"]],
        },
    }
    code = """
async function observe(changed, point) {
    const o = {names:["x"],dump(){return this.names.join("");},load(data){return Object.fromEntries([...data].map(k => [k, true]));}};
    if (changed) o.names.push("y");
    point("input", o, o.names);
    const value = point.run("operation", o, () => point.invoke(o,"dump"));
    return point.run("read", o, () => {
        point.consume(o, "load", value);
        return {initial:value, fields:point.fields()};
    });
}
"""
    assert measured(path, code, "row.js")["reached"]
    for wrong in [
        code.replace('point.consume(o, "load", value)', "o.load(value)"),
        code.replace("point.consume(o,", "point.consume({...o},"),
        code.replace("initial:value", "initial:[]"),
        code.replace("point.fields()", "point.fields().slice(0,1)"),
        code.replace(
            "point.fields()", '["x","y"].map(key => ({key,present:false,value:null}))'
        ),
        code.replace("o.names.push", "o.names.unshift"),
    ]:
        assert not measured(path, wrong, "row.js")["reached"]


def test_setting_moves_across_creation_without_replacing_the_created_object():
    path = {
        "origin": "program",
        "decision": {"operation": "setMode", "consumer": "use", "exit": "observation"},
        "requirements": {
            "creation_order": {
                "write": "setMode",
                "factory": "build",
                "field": "flag",
                "settings": [{}, {"flag": ["boolean", True]}],
            }
        },
    }
    code = """
async function observe(changed, point) {
    let state;
    function setMode(options) { state = options.flag; }
    function build() { return {saved:state, use() {return this.saved;}}; }
    point.setup(setMode, {});
    if (!changed) point.setup(setMode, {flag:true});
    const o = point.setup(build);
    if (changed) point.setup(setMode, {flag:true});
    point("input", o, null);
    const out = point.run("operation", o, () => point.invoke(o, "use"));
    return point.run("read", o, () => ({value:out ?? null}));
}
"""
    assert measured(path, code, "row.js")["reached"]
    for broken in [
        code.replace("if (!changed)", "if (changed)").replace(
            "if (changed) point.setup(setMode, {flag:true});\n    point(",
            "if (!changed) point.setup(setMode, {flag:true});\n    point(",
        ),
        code.replace(
            "const o = point.setup(build);", "point.setup(build); const o = build();"
        ),
        code.replace("flag:true", "flag:false"),
        code.replace("if (changed) point.setup", "if (changed) setMode"),
    ]:
        assert not measured(path, broken, "row.js")["reached"]


def test_two_direct_edges_preserve_every_intermediate():
    path = {
        "origin": "program",
        "kind": "input",
        "at": {"use": "U1", "call": 3, "receiver": None},
        "window": [
            {
                "use": "U1",
                "call": 2,
                "api": "wrap",
                "receiver": None,
                "direct": {"arg0": 3},
            },
            {
                "use": "U1",
                "call": 1,
                "api": "finish",
                "receiver": None,
                "direct": {"arg0": 2},
            },
        ],
        "decision": {
            "operation": "start",
            "subject": None,
            "consumed_at": ["U1", 1],
            "exit": "observation",
        },
    }
    code = """
def start(x): return [x]
def wrap(x): return [x]
def finish(x): return len(x)
def observe(changed, point):
    x = point('input', None, 5 if changed else 4)
    def work():
        data = point.call(None, start, x)
        box = point.consume(None, wrap, data)
        return point.consume(None, finish, box)
    value = point.run('operation', None, work)
    return point.run('read', None, lambda: value)
"""
    assert measured(path, code)["reached"]
    assert not measured(path, code.replace("finish, box", "finish, data"))["reached"]


def test_consumption_join_preserves_both_origin_and_intermediate():
    path = {
        "origin": "program",
        "kind": "input",
        "at": {"use": "U1", "call": 0, "receiver": None},
        "decision": {
            "operation": "create",
            "subject": None,
            "exit": "observation",
            "consumed_at": ["U1", 2],
        },
        "window": [
            {
                "use": "U1",
                "call": 1,
                "receiver": 0,
                "direct": {"receiver": 0},
                "api": "encode",
            },
            {
                "use": "U1",
                "call": 2,
                "receiver": 0,
                "direct": {"receiver": 0, "arg0": 1},
                "api": "decode",
            },
        ],
    }
    code = """
function create(n) {return {encode() {return [n]}, decode(v) {return v[0]}};}
async function observe(changed, point) {
    const n = point("input", null, changed ? 1 : 2);
    const value = point.run("operation", null, () => {
        const o = point.call(null, create, n);
        const saved = point.consume(o, "encode");
        return point.consume(o, "decode", saved);
    });
    return point.run("read", null, () => value);
}
"""
    assert measured(path, code, "row.js")["reached"]
    for wrong in [
        code.replace('o, "decode"', 'create(n), "decode"'),
        code.replace(", saved);", ", [...saved]);"),
    ]:
        assert not measured(path, wrong, "row.js")["reached"]


def test_consumption_through_actual_constructor():
    path = {
        "origin": "program",
        "kind": "input",
        "at": {"use": "U1", "call": 0, "receiver": None},
        "decision": {
            "operation": "wrap",
            "subject": None,
            "exit": "observation",
            "consumed_at": ["U1", 2],
        },
        "window": [
            {
                "use": "U1",
                "call": 1,
                "receiver": None,
                "direct": {"arg0": 0},
                "api": "Box",
                "construct": True,
            },
            {
                "use": "U1",
                "call": 2,
                "receiver": 1,
                "direct": {"receiver": 1},
                "api": "read",
            },
        ],
    }
    code = """
function wrap(n) {return [n];}
class Box {constructor(items) {this.items = items;} read() {return this.items[0];}}
async function observe(changed, point) {
    const n = point("input", null, changed ? 1 : 2);
    const value = point.run("operation", null, () => {
        const data = point.call(null, wrap, n);
        const box = point.consume(null, Box, data);
        return point.consume(box, "read");
    });
    return point.run("read", null, () => value);
}
"""
    assert measured(path, code, "row.js")["reached"]
    assert not measured(path, code.replace("Box, data", "Box, [n]"), "row.js")[
        "reached"
    ]
