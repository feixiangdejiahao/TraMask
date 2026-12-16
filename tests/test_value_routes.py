"""Only change a value on a path that reaches a concrete observation."""

import pytest

from eviweave.behavior_paths import Uses
from eviweave.value_routes import value_routes
from tests.path_fixtures import call_sites


def routes(*texts):
    programs = [
        {
            "text": text,
            "path": "/app/demo.ts",
            "ranges": [[0, len(text.encode())]],
            "parts": [],
            "source": str(i),
            "id": str(i),
            "kind": "formal_test",
        }
        for i, text in enumerate(texts)
    ]
    ws = {
        "indices": [0],
        "neighbors": [1],
        "uses": [dict(programs[0], label="U1"), dict(programs[1], label="X1")],
    }
    return list(value_routes(Uses(ws, programs, call_sites(programs), (), "", {})))


TREE = """import { build } from '/app/form';
const form = build({$ref:'#/library/Folder', library: {
    Folder: {type:'object',properties:{files:{type:'array',items:{$ref:'#/library/Folder'}}}}
}});
print(form.accept({}),form.accept({files:[{}]}));"""

ALTERNATIVE = """import { build } from './form';
const result = build({$ref:'#/library/Chain', library: {
    Chain: {oneOf:[{type:'object',properties:{next:{$ref:'#/library/Chain'}}},{type:'number'}]}
}});
print(result.accept(17),result.accept({next:{}}));"""


def test_transfer_to_nested_reference_preserves_pointer_and_uses_donor_sample():
    (edit,) = routes(TREE, ALTERNATIVE)
    start, end = edit.delta.span
    assert TREE.encode()[start:end] == b"{$ref:'#/library/Folder'}"
    assert edit.slot.endswith("files.items")
    assert (
        edit.delta.after
        == '{"oneOf": [{"$ref": "#/library/Folder"}, {"type": "number"}]}'
    )
    assert "17" in edit.read and "files:[{}]" in edit.read
    assert "input.files[*]" in edit.read


@pytest.mark.parametrize(
    "other",
    [
        ALTERNATIVE.replace("./form", "./unrelated"),
        ALTERNATIVE.replace("accept", "inspect"),
        ALTERNATIVE.replace("17", "'bad'"),
        ALTERNATIVE.replace("next:{}", "other:{}"),
        ALTERNATIVE.replace("next:{$ref:'#/library/Chain'}", "next:{$ref:'#/other'}"),
        ALTERNATIVE.replace("oneOf:[", "oneOf:false,unused:["),
        ALTERNATIVE.replace("properties:{next:", "properties:null,unused:{next:"),
    ],
)
def test_require_same_constructor_consumer_traversal_and_alternative(other):
    assert not routes(TREE, other)


PROVIDER = """import { Engine } from 'widget';
const task = start(() => effect(function*() {
    const data = yield input();
    return Bundle.of(new Packet(data));
}));
const { send, close } = Engine.open(register(task));
const answer = await send(new Ticket(8));
print(answer.kind, await answer.raw());
close();"""

READER = """import { Codec, Adapter } from 'widget';
const read = Adapter.open(Codec.decode({cost:3}));
const response = await read(new Ticket(4));
check(await response.decode(), {cost:3});"""


def test_callback_payload_through_factory_and_awaited_result():
    (edit,) = routes(PROVIDER, READER)
    assert edit.delta.before == "Bundle.of(new Packet(data))"
    assert edit.delta.after == "new Packet(data)"
    assert "send(new Ticket(8))" in edit.keep
    assert "answer.decode()" in edit.read
    assert "answer.kind" in edit.read
    assert edit.consumer == edit.window[-2]
    assert edit.observation.calls == (edit.at, *edit.window[:-1])
    assert edit.observation.read_owner == edit.donor[0]
    assert READER.encode()[slice(*edit.observation.read)] == b"response.decode()"


@pytest.mark.parametrize(
    "host,other",
    [
        (PROVIDER.replace("register(task)", "register(other)"), READER),
        (PROVIDER.replace("send(new", "unrelated(new"), READER),
        (PROVIDER.replace("answer.raw()", "earlier.raw()"), READER),
        (PROVIDER, READER.replace("Ticket(4)", "Different(4)")),
        (PROVIDER, READER.replace("widget", "other")),
        (PROVIDER, READER.replace(", {cost:3}", ", {cost:9}")),
        (PROVIDER, READER.replace("response.decode()", "response.other()")),
    ],
)
def test_no_edit_for_unconnected_return_invocation_or_observation(host, other):
    assert not routes(host, other)


def test_a_callback_interval_is_not_dynamic_evidence_of_consumption():
    from eviweave.path_trace import trace_requirements
    from tests.path_fixtures import proposals

    [choice] = [
        r for r in proposals(PROVIDER, READER) if r["path"]["slot"] == "callback return"
    ]
    obligation = trace_requirements(choice["path"])
    assert obligation["unverified_consumer"] == choice["path"]["decision"]["consumer"]
