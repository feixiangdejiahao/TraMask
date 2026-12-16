"""Dependencies, feasible edits and schedule evidence are distinct."""

from hashlib import sha256

from eviweave.behavior_paths import Uses
from tests.path_fixtures import call_sites, proposals

HOST = """async function run() {
const machine = create();
let count = 0;
const make = () => (() => { count++; });
machine.prepare(make());
await machine.run({wait: true},);
console.log(count);
}"""
PEER = """async function other() {
const m = create();
await m.run();
}"""


def test_retain_captured_write_and_omit_only_the_observed_operand():
    (r,) = proposals(HOST, PEER)
    p = r["path"]
    assert p["kind"] == "binding" and p["conditions"] == (("captured_write", "count"),)
    assert p["decision"]["consumer"] == "run"
    assert "machine.run()" in r["variant"] and "count" in r["read"]
    assert r["hypothesis"]["status"] == "unverified"
    assert not proposals(HOST, PEER.replace("create()", "otherFactory()"))
    assert not proposals(HOST, PEER, HOST.replace("{wait: true},", ""))


def test_callback_read_cannot_be_just_a_name_match():
    for changed in [
        HOST.replace("count++;", "let count = 0; count++;"),
        HOST.replace("count++;", "let count = 9;"),
        HOST.replace("machine.prepare(make());", "unrelated(make());"),
        HOST.replace("console.log(count);", "console.log(other);"),
    ]:
        assert not proposals(changed, PEER)


def test_opposite_declared_default_must_have_a_missing_continuation():
    use = """from pkg import build
obj = build("x", extra=True)
v = submit(obj)
print(v.name)
"""
    alt = """from pkg import build
obj = build("x")
"""

    def run(other, default):
        return proposals(
            use,
            other,
            suffix="py",
            sources=[
                ("/app/pkg.py", f"def build(key, extra={default}): return key".encode())
            ],
        )

    (r,) = run(alt, False)
    assert r["path"]["kind"] == "binding"
    assert r["path"]["decision"]["operation"] == "pkg.build"
    assert r["path"]["decision"]["consumer"] == "submit"
    assert "extra=True" in r["variant"] and "v.name" in r["read"]
    assert not run(alt, True)
    assert not run(alt + "v = submit(obj)\nprint(v.name)", False)


def test_omission_coverage_depends_on_all_witnesses_and_fixed_consumer_inputs():
    omitted = 'from pkg import build\nobj = build("x")\n'
    observe = "v = submit(obj, True)\nprint(v.name)"
    host = omitted.replace('build("x")', 'build("x", extra=True)') + observe

    def bindings(*others):
        rows = proposals(
            host,
            *others,
            suffix="py",
            sources=[("/app/pkg.py", b"def build(key, extra=False): return key")],
        )
        return [r for r in rows if r["path"]["kind"] == "binding"]

    other_mode = omitted + observe.replace("True", "False")
    assert bindings(other_mode)
    assert not bindings(omitted, omitted + observe)
    assert not bindings(omitted + observe, other_mode)


def test_return_evidence_needs_an_exact_flow_to_the_named_slot():
    code = "const o = prepare(3); const r = send(o, 4); print(r.name);"
    p = {
        "id": "one",
        "label": "U1",
        "kind": "direct_script",
        "path": "x.ts",
        "text": code,
    }
    w = {"uses": [p], "indices": [0], "neighbors": []}
    sites = call_sites([p])
    producer, consumer = sites[0]["sites"][:2]
    locs = [("prepare", *producer["range"])]
    frame = {
        "program": "one",
        "returned_proposal_ref": 0,
        "source_binding": {
            "basis": "exact_native_source_call",
            "output_refs": [{"output_slot": 0}],
        },
        "target_port_bindings": [
            {
                "root_port": k,
                "target": "send",
                "target_ranges": [consumer["range"]],
                "provider_ranges": locs,
            }
            for k in ("arg0", "arg1")
        ],
    }
    prior = [
        {
            "A": "one",
            "B": "no-longer-in-panel",
            "source_frames": [frame],
            "source_relations": [],
        }
    ]
    index = Uses(w, [p], sites, prior, "", {})
    assert index.dependencies == {("U1", 1): [("return", "arg0", ("U1", 0))]}
    assert not index.relations


def test_consumer_keeps_only_the_witnessed_receiver_component():
    host = """package p
func Probe() {
    first, second := prepare()
    left := first.send(flag(true))
    right := second.send(flag(true))
    show(left.id, right.id)
}
"""
    donor = "package p\nfunc Other() { show(flag(false)) }"
    sites = call_sites([{"path": "x.go", "text": host}])[0]["sites"]
    name = sha256(host.encode()).hexdigest()
    frame = {
        "program": name,
        "returned_proposal_ref": 0,
        "source_binding": {
            "basis": "exact_native_source_call",
            "output_refs": [{"output_slot": 1}],
        },
        "target_port_bindings": [
            {
                "root_port": "receiver",
                "target": "send",
                "target_ranges": [s["range"] for s in sites if s["api"] == "send"],
                "provider_ranges": [("prepare", *sites[0]["range"])],
            }
        ],
    }
    prior = [
        {"A": name, "B": "other", "source_frames": [frame], "source_relations": []}
    ]
    rows = proposals(host, donor, suffix="go", issue="flag send", prior=prior)
    first, second = sorted(rows, key=lambda row: row["path"]["at"]["call"])
    assert not first["path"]["dependencies"]
    assert second["path"]["dependencies"] == [
        {"at": ("U1", 3), "kind": "return", "role": "receiver", "peer": ("U1", 0)}
    ]
    assert not second["path"]["links"]


def test_equal_cardinality_is_not_dominance():
    from eviweave.path_selection import _fronts

    profiles = [frozenset(s) for s in ["abc", "bcd", "ab", "b", "a", "e", ""]]
    levels = _fronts(profiles)
    assert [levels[p] for p in profiles] == [0, 0, 1, 2, 2, 0, 3]
