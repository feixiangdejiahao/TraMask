from eviweave.behavior_paths import Uses
from eviweave.observation_windows import callback_windows
from eviweave.pair_guidance import pair_material, resolve_pair
from tests.path_fixtures import call_sites

HOST = """let actions = {};
global.Bus = {start: fn => actions.start = fn, stop: fn => actions.stop = fn};
connect();
actions.start(5);
actions.stop();
expect(global.send).to.have.been.calledWith('done');
"""
PEER = """function connect() {
    Bus.start(x => send('started', x));
    Bus.stop(() => send('done'));
}"""


def uses(host=HOST, peer=PEER):
    programs = [
        {
            "label": "U1",
            "kind": "formal_test",
            "text": host,
            "name": "host",
            "path": "/app/user.js",
        },
        {
            "label": "X1",
            "kind": "production_callback",
            "text": peer,
            "name": "peer",
            "path": "/app/api.js",
        },
    ]
    ws = {"indices": [0], "neighbors": [1], "uses": programs}
    return Uses(ws, programs, call_sites(programs), [], "check termination", {})


def test_callback_observation_splits_two_actions_before_publication():
    (c,) = callback_windows(uses())
    assert c.at[0] == "U1" and c.donor[0] == "X1"
    assert "send('done')" in c.read
    assert c.variant.index("actions.start(5)") < c.variant.index("actions.stop()")
    for host in (
        HOST.replace("actions.stop()", "other.stop()"),
        HOST.replace("global.Bus", "global.NotBus"),
        HOST.replace("global.send", "global.sender"),
        HOST.replace("expect(global.send)", "// expect(global.send)"),
        HOST.replace("'done'", "'unknown'"),
    ):
        assert not list(callback_windows(uses(host)))
    for other in (
        PEER.replace("send('done')", "notify('done')"),
        PEER.replace("Bus.stop", "Other.stop"),
        PEER.replace("Bus.stop", "} function separate() { Bus.stop"),
        PEER.replace("'started'", "'done'"),
    ):
        assert not list(callback_windows(uses(peer=other)))


def test_semantic_decision_bindings_are_occurrences_and_no_invalid_replacement():
    index = uses()
    source = pair_material("check termination", index, {}, [])
    proposal = {
        "target": "A1",
        "source": "B1",
        "keep": "the bus",
        "control": "stop",
        "variant": "start then stop",
        "read": "events",
    }
    chosen = resolve_pair(source, proposal)
    assert chosen["path"]["at"] == index.anchor(("U1", 0))
    assert chosen["path"]["from_use"] == index.anchor(("X1", 0))
    offered = pair_material("check termination", index, {}, [chosen])
    assert resolve_pair(offered, {"choose": "G1"}) == chosen
    for invalid in [
        dict(proposal, source="A1"),
        dict(proposal, target="A0"),
        dict(proposal, variant="stop"),
        {"abstain": "ambiguous"},
        {"choose": "G2"},
        None,
    ]:
        assert "invalid" in resolve_pair(offered, invalid)
    assert resolve_pair(source, {"choose": "G1"}) == {
        "invalid": "unavailable or ambiguous choice"
    }
    assert "invalid" in resolve_pair(offered, dict(proposal, choose="G1"))
