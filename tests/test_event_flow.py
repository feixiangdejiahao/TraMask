"""Properties of local event receipts under source-preserving edits."""

import json

import pytest

from eviweave.event_flow import event_flow
from eviweave.operation_contexts import operation_sites
from eviweave.program_search import program_profile


def analyze(text, path="example.ts"):
    program = {"path": path, "text": text}
    sites = operation_sites(program_profile(program))
    events = event_flow(program, sites)
    assert json.loads(json.dumps(events)) == events
    names = [c["api"] for c in sites["sites"]]
    return names, events


@pytest.mark.parametrize("temporary", [False, True])
def test_operand_frontier_and_state_survive_extracting_temporaries(temporary):
    def sample(name):
        if temporary:
            return f"const {name} = rule(makeKey()); db.scan({name});"
        return "db.scan(rule(makeKey()));"

    names, events = analyze(f"""
        const db = connect();
        const child = db.branch();
        const other = connect();
        {sample("first")}
        other.write();
        child.write();
        {sample("second")}
    """)
    a, b = (i for i, name in enumerate(names) if name == "scan")
    assert events[b]["previous"] == a
    for i in (a, b):
        (source,) = events[i]["sources"]["arg0"]
        assert events[i]["direct"]["arg0"] == source
        assert names[source] == "rule"
        assert names[events[source]["sources"]["arg0"][0]] == "makeKey"
    (action,) = events[b]["state"]
    assert names[action] == "write"
    assert names[events[action]["receiver"]] == "branch"


def test_no_constant_independent_or_conditional_change_is_reported_as_a_transition():
    _, events = analyze("""
        const db = connect();
        const other = connect();
        db.scan();
        const k = 4;
        other.write();
        if (flag) db.write();
        db.scan();
    """)
    assert events[-1]["previous"] is not None
    assert events[-1]["state"] == []


@pytest.mark.parametrize("action", ["db.write();", "const ignored = db.write();"])
def test_unused_local_copy_does_not_change_the_receiver_action(action):
    names, events = analyze(f"""
        const db = connect();
        db.scan();
        noop(db);
        {action}
        db.scan();
    """)
    assert events[-1]["state"] == [names.index("write")]
    assert events[names.index("noop")]["direct"] == {"arg0": names.index("connect")}


@pytest.mark.parametrize(
    ("between", "same"),
    [
        ("name = 'next';", False),
        ("if (flag) name = 'next';", False),
        ("{ const name = 'inner'; }", True),
        ("unrelated = 'next';", True),
    ],
)
def test_repeated_nested_arguments_require_the_same_visible_binding(between, same):
    names, events = analyze(f"""
        const db = connect();
        let name = 'first';
        db.scan(key(name));
        db.write();
        {between}
        db.scan(key(name));
    """)
    scan = events[names.index("scan", names.index("write"))]
    assert scan["previous"] == (names.index("scan") if same else None)
    assert scan["state"] == ([names.index("write")] if same else [])


@pytest.mark.parametrize("reuse", [True, False])
def test_saved_key_is_not_recomputed_at_its_use(reuse):
    _, events = analyze(f"""
        const db = connect();
        let name = 'first';
        const first = key(name);
        db.scan(first);
        db.write();
        name = 'next';
        const second = key(name);
        db.scan({"first" if reuse else "second"});
    """)
    assert bool(events[-1]["state"]) is reuse


def test_alias_is_preserved_but_member_and_fresh_receiver_are_distinct():
    names, events = analyze("""
        let db = connect();
        const alias = db;
        alias.scan();
        db.update();
        db.scan();
        const nested = db.item;
        nested.scan();
        db = connect();
        db.scan();
    """)
    first, repeat, nested, fresh = (e for k, e in zip(names, events) if k == "scan")
    assert first["receiver"] == repeat["receiver"] == names.index("connect")
    assert repeat["state"] == [names.index("update")]
    assert nested["receiver"] is None
    assert fresh["receiver"] != first["receiver"]
    assert fresh["previous"] is None


def test_shadowed_local_and_reassigned_alias_do_not_change_outer_object():
    names, events = analyze("""
        const db = connect();
        let alias = db;
        alias.scan();
        { const db = connect(); db.shadowWrite(); }
        alias = connect();
        alias.write();
        db.persist();
        db.scan();
    """)
    assert events[-1]["receiver"] == names.index("connect")
    assert events[-1]["state"] == [names.index("persist")]


@pytest.mark.parametrize(
    "guard", ["if (flag) { db = open(); }", "flag && (db = open());"]
)
def test_conditional_rebinding_is_not_a_unique_subject(guard):
    _, events = analyze(f"""
        let db = open();
        {guard}
        db.read(); db.write(); db.read();
        scan(db); update(db); scan(db);
    """)
    assert events[-4]["receiver"] is None
    assert not any(e["state"] for e in events)


def test_sibling_allocations_are_not_the_same_subject():
    _, events = analyze("""
        const db = open();
        const left = db.branch();
        const right = db.branch();
        left.read(); right.write(); left.read();
    """)
    assert events[-1]["previous"] is not None
    assert events[-1]["state"] == []


def test_field_derived_from_call_is_not_a_copy_of_the_entire_result():
    names, events = analyze("""
        const source = load();
        const copy = source;
        const field = source.data;
        submit(copy, field, source.items[0]);
    """)
    assert events[-1]["direct"] == {"arg0": names.index("load")}
    assert all(events[-1]["sources"].values())


@pytest.mark.parametrize("name", ["this.data", "library", "context.shared.store"])
def test_external_receiver_is_stable_until_replaced(name):
    _, events = analyze(f"""
        {name}.scan(1);
        {name}.write();
        {name}.scan(1);
        {name} = replacement;
        {name}.scan(1);
    """)
    assert events[2]["previous"] == 0
    assert events[2]["receiver"] is None
    assert events[2]["state"] == []
    assert events[-1]["previous"] is None


def test_rebinding_parent_invalidates_descendant_even_when_conditional():
    _, events = analyze("""
        parent.child.scan();
        if (pending) parent = next;
        parent.child.scan();
    """)
    assert events[-1]["previous"] is None


def test_repeated_parameter_call_is_local_to_one_function_and_argument_form():
    _, events = analyze(
        """def fetch(self):
    self.audit(1)
    self.audit(2)
    self.audit(1)
def verify(self):
    self.audit(1)
""",
        "example.py",
    )
    assert [e["previous"] for e in events] == [None, None, 0, None]


def test_first_read_uses_byte_ranges_and_excludes_writes():
    text = """def run():
    packet = decode("中文")
    packet.key = 3
    print(packet.items[0].name, packet.unrelatedFieldWithALongerName)
"""
    names, events = analyze(text, "example.py")
    read = events[names.index("decode")]["read"]
    assert text.encode()[slice(*read)] == b"packet.items[0].name"


def test_go_calls_have_the_same_subject_only_inside_the_same_block():
    names, events = analyze(
        """package db
    func run() {
        db := Connect()
        db.Scan()
        db.Write()
        db.Scan()
    }
    """,
        "example.go",
    )
    assert events[-1]["state"] == [names.index("Write")]


def test_unsupported_language_retains_profile_issue_without_fake_events():
    data = {"path": "sample.sql", "text": "select value();"}
    sites = operation_sites(program_profile(data))
    assert event_flow(data, sites) == []
    assert sites["issues"][0]["kind"] == "unsupported_source_format"
