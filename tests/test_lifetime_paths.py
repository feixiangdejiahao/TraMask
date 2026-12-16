"""Ordered paths survive renaming and fail closed on missing transitions."""

import json
import subprocess

from eviweave.combination_guidance import writer_input
from eviweave.field_lifetimes import lifetime_paths
from eviweave.pair_guidance import pair_material
from eviweave.reentry_contrast import reentry_case, reentry_request, resolve_reentry
from tests.test_pair_guidance import uses

# This is executable JS. No dependency on any specific delivery, prompt or signal.
SOURCE = """class Ticket {
    view = { retired: false }
    release() { this.view.retired = true }
}
class Desk {
    #previous
    replace(handler) {
        this.#visit()
        const ticket = new Ticket()
        this.#previous = ticket
        this.busy = true
        return handler(ticket.view).then(() => this.#finish(ticket))
    }
    #visit() { this.#drop() }
    #drop() { this.#previous?.release() }
    #finish(ticket) {
        if (ticket !== this.#previous) return
        this.#previous = undefined
        this.busy = false
    }
}"""


def analyze(text, suffix="js"):
    path = f"ticket.{suffix}"
    return lifetime_paths(
        [{"path": path, "kind": "implementation_change"}],
        [("/app/" + path, text.encode())],
    )


def test_two_hops_completion_guard_and_observation_in_a_real_client():
    (path,), issues = analyze(SOURCE)
    assert not issues
    assert path["event"] == "fulfilled" and path["capture"]["text"] == "ticket.view"
    assert [(g["text"], g["required"]) for g in path["guards"]] == [
        ("(ticket !== this.#previous)", False)
    ]
    assert path["checkpoints"][0]["property"] == "busy"
    for step in [*path["source_steps"], *path["guards"], path["capture"]]:
        assert SOURCE.encode()[slice(*step["span"])].decode() == step["text"]
    run = (
        SOURCE
        + """
const result = []
for (const complete of [false,true]) {
    const owner = new Desk()
    let first,resolve,observed,calls=0
    const pending = new Promise(r => resolve = r)
    const handler = view => {
        if (++calls===1) { first=view; return pending }
        observed={calls,retired:first.retired,same:view===first}
        return Promise.resolve()
    }
    const finished=owner.replace(handler)
    if(complete) {resolve();await finished}
    const busy=owner.busy
    const second=owner.replace(handler)
    resolve()
    await Promise.all([finished,second])
    result.push({busy,...observed})
}
console.log(JSON.stringify(result))
"""
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", run],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(result.stdout) == [
        {"busy": True, "calls": 2, "retired": True, "same": False},
        {"busy": False, "calls": 2, "retired": False, "same": False},
    ]


def test_initialization_and_unbound_callback_are_not_intervening_clears():
    paths, issues = analyze(
        """class Reader:
    def __init__(self):
        self.active = None
    def update(self, target):
        old = self.active.value
        self.active = target
        return old
""",
        "py",
    )
    assert not paths and issues[0]["reason"] == "initialization cannot intervene"
    paths, issues = analyze(
        SOURCE.replace("then(() => this.#finish(ticket))", "then(() => done())")
    )
    assert not paths and "private clear" in issues[0]["reason"]
    early_await = (
        SOURCE.replace("replace(handler)", "async replace(handler)")
        .replace("this.#visit()", "await previous(); this.#visit()")
        .replace(
            "return handler(ticket.view).then(() => this.#finish(ticket))",
            "this.#finish(ticket)",
        )
    )
    paths, issues = analyze(early_await)
    assert not paths and "after install" in issues[0]["reason"]
    for changed in (
        SOURCE.replace("this.#visit()", "this.#previous = undefined; this.#visit()"),
        SOURCE.replace("this.#previous?.release()", "other.#previous?.release()"),
        SOURCE.replace("this.#visit()", "defer(() => this.#visit())"),
    ):
        assert not analyze(changed)[0]


def test_public_clear_is_separate_from_a_deferred_callback_contract():
    (path,), issues = analyze(
        """class Reader:
    def update(self, target):
        old = self.active.value
        self.active = target
        return old
    def clear(self):
        self.active = None
""",
        "py",
    )
    assert path["event"] == "public" and not issues
    assert reentry_case(uses(), "read the preceding object", [path]) is None


def test_a_qualified_pair_keeps_the_original_owner_and_rejects_schedule_edits():
    host = """const saved = []
const desk = new Desk()
desk.replace(view => {saved.push(view); return new Promise(() => {})})
desk.replace(view => {saved.push(view); return Promise.resolve()})
const k = saved.length - 2
console.log(saved[k].retired, desk.loading, saved.length)
// saved[0].oldState
"""
    donor = """const gate = deferred()
const desk = new Desk()
desk.replace(() => gate.result)
gate.finish('ok')
"""
    index = uses(host, donor)
    index.uses["X1"]["kind"] = "usage_example"
    paths, _ = analyze(SOURCE)
    case = reentry_case(index, "Does release still apply?", paths)
    request = reentry_request(case, paths)
    assert reentry_request(dict(case, offer={"rank": 1}), paths) is None
    assert [r["observer"] for r in case["reads"]] == ["retired"]
    key = {text: k for k, text in case["snippets"].items()}
    roles = request["text"].split("CLIENT ROLES\n")[1].split("\n\n")[0]
    assert case["target"] in roles and "retired" in roles
    assert key["gate.finish('ok')"] in roles
    answer = {
        "path": "F1",
        "target": case["target"],
        "source": key["gate.finish('ok')"],
        "again": key[
            "desk.replace(view => {saved.push(view); return Promise.resolve()})"
        ],
        "observer": "retired",
    }
    result = resolve_reentry(case, request, answer)
    assert result["path"]["field"] == paths[0]
    assert result["host"] == "U1" and result["donor"] == "X1"
    assert "view.retired" in result["read"]
    assert "gate.finish" not in result["control"] and "gate.finish" in result["variant"]
    assert "bounded loop" in result["variant"]
    assert result["variant"].index("On timeout") < result["variant"].index(
        "desk.replace"
    )
    assert "without sending the next input" in result["variant"]
    assert (
        result["path"]["at"]["use"] == "U1"
        and result["path"]["from_use"]["use"] == "X1"
    )
    _, message = writer_input(
        list(index.uses.values()), result, "test/output.js", "vitest"
    )
    assert result["read"] in message
    frozen = dict(pair_material("Does release still apply?", index, {}, []), a=0, b=1)
    fixed = reentry_request(frozen, paths)
    assert resolve_reentry(frozen, fixed, answer)["read"] == result["read"]
    trigger = key["desk.replace(() => gate.result)"]
    assert resolve_reentry(case, request, dict(answer, source=trigger)) == {
        "invalid": "unbound completion occurrence"
    }
    assert resolve_reentry(case, request, dict(answer, again=answer["source"])) == {
        "invalid": "completion cannot also trigger re-entry"
    }
    for action in ["new Promise(() => {})", "Promise.resolve()", "gate.finish('ok')"]:
        bad = dict(answer, again=key[action])
        assert "invalid" in resolve_reentry(case, request, bad)
        assert "invalid" in resolve_reentry(frozen, fixed, bad)
    # A preselected pair can offer a trigger only, without claiming it settles.
    fixed_answer = dict(answer, source=trigger, again=trigger)
    weaker = resolve_reentry(frozen, fixed, fixed_answer)
    assert "using B's" not in weaker["variant"]
    assert (
        weaker["variant"].split("On that same owner")[1]
        == weaker["control"].split("On that same owner")[1]
    )
    for observer in ["oldState", "length", "loading"]:
        bad = dict(answer, observer=observer)
        assert "invalid" in resolve_reentry(case, request, bad)
        assert "invalid" in resolve_reentry(frozen, fixed, bad)
    for bad in [
        dict(answer, read="inspect latest"),
        dict(answer, control=[]),
        dict(answer, field="another"),
        dict(answer, observer="newProperty"),
        dict(answer, target=answer["again"]),
        dict(answer, again="B123"),
        dict(answer, source=case["target"]),
        {"abstain": "no applicable requirement"},
    ]:
        assert "invalid" in resolve_reentry(case, request, bad)


def test_registration_can_be_driven_only_through_an_injected_live_input():
    paths, _ = analyze(
        SOURCE.replace(
            "replace(handler) {",
            """constructor({channel, handler}) {
        channel.on("tick", () => this.#replace(handler))
    }
    #replace(handler) {""",
        )
    )
    host = """const saved = []
let stream = makeStream()
const desk = new Desk({channel: stream, handler: view => {
    saved.push(view)
    return new Promise(() => {})
}})
const bag = new Map()
desk.open()
stream.emit("tick")
send(stream, "tick")
send(other, "tick")
stream = makeStream()
stream.emit("other")
console.log(saved[0].retired)
"""
    donor = """const gate = deferred()
const channel = makeStream()
const desk = new Desk({channel, handler: () => gate.result})
gate.finish("ok")
channel.emit("tick")
"""
    index = uses(host, donor)
    index.uses["X1"]["kind"] = "usage_example"
    case = reentry_case(index, "Read the saved ticket on the next tick", paths)
    request = reentry_request(case, paths)
    roles = json.loads(request["text"].split("CLIENT ROLES\n")[1].split("\n\n")[0])
    assert {case["snippets"][k] for k in roles["again"]} == {
        'stream.emit("tick")',
        'send(stream, "tick")',
        'channel.emit("tick")',
    }
    for key, action in case["snippets"].items():
        answer = {
            "path": "F1",
            "target": roles["target"],
            "source": roles["source"][0],
            "again": key,
            "observer": "retired",
        }
        result = resolve_reentry(case, request, answer)
        if key in roles["again"]:
            assert action in result["control"] and action in result["variant"]
        else:
            assert "invalid" in result


def test_collection_completion_must_share_an_object_with_the_owner_callback():
    host = """let old
const desk = new Desk()
desk.replace(view => {old = view})
console.log(old.retired)
"""
    donor = """const tasks = new Map()
const desk = new Desk()
desk.replace(() => new Promise(done => tasks.set(key, done)))
tasks.get(key)('ok')
"""
    paths, _ = analyze(SOURCE)

    def select(a, b):
        index = uses(a, b)
        index.uses["X1"]["kind"] = "usage_example"
        return reentry_case(index, "", paths)

    case = select(host, donor)
    assert [case["snippets"][key] for key in case["completion"]] == [
        "tasks.get(key)('ok')"
    ]
    assert select(host, donor.replace("tasks.get", "other.get")) is None
    assert (
        select(host, donor.replace("tasks.get(key)('ok')", "Promise.resolve('ok')"))
        is None
    )
    assert select(host.replace("desk.replace", "other.replace"), donor) is None
    assert select(host.replace("old = view", "old = unrelated"), donor) is None
    assert (
        select(host.replace("console.log", "old = unrelated; console.log"), donor)
        is None
    )
    assert (
        select(
            host.replace(
                "console.log(old.retired)",
                "{ const old = {}; console.log(old.retired) }",
            ),
            donor,
        )
        is None
    )


def test_reentry_requires_a_saved_object_and_an_actual_property_observation():
    host = """const saved = []
const desk = new Desk()
desk.replace(view => {saved.push(view); return new Promise(() => {})})
desk.replace(view => {saved.push(view); return Promise.resolve()});
console.log(saved[0].retired === true)
"""
    donor = """const gate = deferred()
const desk = new Desk()
desk.replace(() => gate.result)
gate.finish("ok")
"""
    paths, _ = analyze(SOURCE)

    def select(text):
        index = uses(text, donor)
        index.uses["X1"]["kind"] = "usage_example"
        return reentry_case(index, "Check the previous ticket", paths)

    prepend = host.replace("[]", "new Array()").replace("push", "unshift")
    for text, field in (
        (host, b"saved[0].retired"),
        (prepend.replace("saved[0]", "saved[1]"), b"saved[1].retired"),
    ):
        (read,) = select(text)["reads"]
        assert read["observer"] == "retired"
        assert text.encode()[slice(*read["read"])] == field
    for method in ("includes", "indexOf", "observe"):
        assert select(host.replace("saved.push", "saved." + method)) is None
    assert select(host.replace("[]", "{ push(v) {} }")) is None
    for expression in (
        "saved[0].retired = true",
        "(saved[0].retired)++",
        "delete saved[0].retired",
        "({x: saved[0].retired} = other)",
    ):
        assert (
            select(host.replace("console.log(saved[0].retired === true)", expression))
            is None
        )
