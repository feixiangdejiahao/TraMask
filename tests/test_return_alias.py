"""Local source equivalence at a returned call; reuse an unrelated widget fixture."""

from eviweave.behavior_paths import Uses
from eviweave.value_routes import _returns
from tests.path_fixtures import call_sites
from tests.test_value_routes import PROVIDER, READER


def alternatives(replacement):
    programs = [
        {
            "text": src,
            "path": "/app/demo.ts",
            "ranges": [[0, len(src.encode())]],
            "parts": [],
            "source": str(i),
            "id": str(i),
            "kind": "formal_test",
        }
        for i, src in enumerate(
            [
                PROVIDER.replace("return Bundle.of(new Packet(data));", replacement),
                READER,
            ]
        )
    ]
    index = Uses(
        {
            "indices": [0],
            "neighbors": [1],
            "uses": [dict(programs[0], label="U1"), dict(programs[1], label="X1")],
        },
        programs,
        call_sites(programs),
        (),
        "",
        {},
    )
    return [e.delta for e in _returns(index, follow_constants=True)]


def test_keep_the_original_payload_operand_and_edit_its_producer_once():
    (wrapped,) = alternatives("const out = Bundle.of(new Packet(data)); return out;")
    assert wrapped.before == "Bundle.of(new Packet(data))"
    assert wrapped.after == "new Packet(data)"
    (value,) = alternatives("const msg = new Packet(data); return Bundle.of(msg);")
    assert value.before == "Bundle.of(msg)"
    assert value.after == "msg"


def test_unproven_alias_is_not_an_immediate_forwarder():
    for src in [
        "let out = Bundle.of(new Packet(data)); out = other; return out;",
        "const out = Bundle.of(new Packet(data)); forward(out); return out;",
        "const out = Bundle.of(new Packet(data)); return other;",
        "const msg = new Packet(data); update(msg); return Bundle.of(msg);",
    ]:
        assert not alternatives(src)
