"""Source-backed configuration and callback reads use the same reverse path index."""

from dataclasses import replace

import pytest

from eviweave.behavior_paths import Uses
from eviweave.consumer_paths import ordered_inputs
from eviweave.observation_windows import callback_windows
from tests.path_fixtures import call_sites
from tests.test_lifetime_contrasts import API, CLIENT, VALUE
from tests.test_pair_guidance import HOST, PEER, uses


def configuration(*texts):
    programs = [
        {
            "id": str(i),
            "source": str(i),
            "label": "X1" if i else "U1",
            "kind": "formal_test",
            "text": text,
            "path": "/app/demo.ts",
            "ranges": [[0, len(text.encode())]],
        }
        for i, text in enumerate(texts)
    ]
    workspace = {
        "indices": [0],
        "neighbors": list(range(1, len(programs))),
        "uses": programs,
    }
    index = Uses(workspace, programs, call_sites(programs), [], "", {})
    changes = list(ordered_inputs(index, index.sites, sources=[("/app/api.ts", API)]))
    return index, changes


def test_factory_read_is_recovered_before_any_donor_can_cross_the_write():
    host, missing = configuration(CLIENT)
    assert not missing
    (path,) = host.reverse.implicit
    assert path.slots == ("configuration", "receiver")
    assert host.text("U1", path.read) == "x.report"
    assert [host.calls[at]["api"].split(".")[-1] for at in path.calls] == [
        "apply",
        "open",
        "begin",
    ]
    for at in path.calls:
        assert at in host.reverse.hosts and path in host.reverse.paths[at]
    index, edits = configuration(CLIENT, VALUE)
    assert len(edits) == 2
    assert all(index.reverse.bind(edit) == path for edit in edits)


def test_dead_factory_consumer_or_write_cannot_be_evidence():
    index, edits = configuration(
        CLIENT.replace("x.begin();", "return; x.begin();"), VALUE
    )
    assert not index.reverse.implicit and not edits
    _, edits = configuration(
        CLIENT, VALUE.replace("configure({", "return; configure({")
    )
    assert not edits


def test_publication_is_not_an_input_return_and_requires_its_registered_read():
    index = uses()
    (edit,) = callback_windows(index)
    path = index.reverse.bind(edit)
    assert path.kinds == ("event",)
    assert path.calls == edit.window
    assert (
        index.text("U1", path.read)
        == "expect(global.send).to.have.been.calledWith('done')"
    )
    assert all(at in index.reverse.hosts for at in path.calls)
    assert all(path in index.reverse.paths[at] for at in path.calls)
    assert path not in {p for _, p, _ in index.reverse.upstream(path.calls)}
    assert index.reverse.bind(replace(edit, observation=None)) != path
    assert not index.reverse.bind(replace(edit, observation=replace(path, read=(0, 1))))
    assert list(callback_windows(index)) == [edit]
    assert index.reverse.paths[edit.at].count(path) == 1


@pytest.mark.parametrize(
    "host,publisher",
    [
        (HOST.replace("expect(", "throw Error(); expect("), PEER),
        (HOST, PEER.replace("() => send('done')", "() => {return; send('done')}")),
        (HOST.replace("global.Bus", "if(false) global.Bus"), PEER),
        (HOST.replace("actions.stop();", "actions.stop(); if(false)"), PEER),
    ],
)
def test_dead_publisher_dispatcher_or_read_does_not_register_a_path(host, publisher):
    index = uses(host, publisher)
    assert not list(callback_windows(index))
    assert not index.reverse.implicit
