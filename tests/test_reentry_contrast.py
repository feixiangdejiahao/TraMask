"""The experiment, not the semantic reviewer, fixes the comparison and read."""

from eviweave.field_lifetimes import replacement_paths
from eviweave.pair_guidance import pair_material
from eviweave.reentry_contrast import bind_reentry
from tests.test_pair_guidance import uses


def test_same_second_action_and_prior_handle_in_both_rows():
    body = """class Bus {
      start() { this.session?.finish(); this.session = begin(); }
      finish() { this.session = undefined; }
    }"""
    (path,), issues = replacement_paths(
        [{"kind": "implementation_change", "path": "bus.ts"}],
        [("/src/bus.ts", body.encode())],
    )
    assert not issues
    sources = pair_material("finish the previous session", uses(), {}, [])
    paths = {"F1": path}
    reply = {
        "target": "A1",
        "source": "B1",
        "path": "F1",
        "setup": "create a bus and start once",
        "hold": "leave pending",
        "complete": "await completion",
        "again": "start the bus again",
        "measure": "saved session status",
    }
    experiment = bind_reentry(sources, paths, reply)
    assert experiment["path"]["field"] == path
    assert all(
        experiment[row].endswith(reply["again"]) for row in ("control", "variant")
    )
    assert "first handle" in experiment["read"]
    for invalid in (
        dict(reply, path="F2"),
        dict(reply, target="B1"),
        dict(reply, source="B99"),
        dict(reply, complete=""),
        dict(reply, complete=reply["hold"]),
        {"abstain": "no witness"},
    ):
        assert "invalid" in bind_reentry(sources, paths, invalid)
