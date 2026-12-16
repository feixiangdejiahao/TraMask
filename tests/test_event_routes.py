"""A schedule change must be transferable on the same operation and setup."""

import pytest

from tests.path_fixtures import proposals

HOST = """const pool = connect();
const key = pool.allocate();
const obj = pool.track(key);
const watch = start();
log(pool.query(watch(key)));
obj.change();
log(pool.query(watch(key)));"""

PEER = """const pool = connect();
const watch = start();
const key = pool.allocate();
const obj = pool.track(key);
obj.change();
log(pool.query(watch(key)));"""


def routes(host, peer, *others):
    return [
        r
        for r in proposals(host, peer, *others)
        if r["path"]["slot"] == "creation order"
    ]


def test_observer_crosses_only_preparation_on_a_shared_subject():
    (row,) = routes(HOST, PEER)
    assert "before const key = pool.allocate()" in row["variant"]
    assert "after const obj = pool.track(key)" in row["control"]
    assert row["keep"].count("pool.query(watch(key))") == 2
    assert "before and after obj.change()" in row["read"]
    already = PEER.replace("obj.change()", "log(pool.query(watch(key))); obj.change()")
    assert not routes(HOST, PEER, already)


@pytest.mark.parametrize(
    "host, peer",
    [
        (HOST.replace("start()", "start(key)"), PEER),
        (HOST.replace("pool.track(key)", "pool.track(other)"), PEER),
        (HOST.replace("watch = start();", "watch = start(); watch = start();"), PEER),
        (HOST.replace("const obj", "cleanup(); const obj"), PEER),
        (HOST.replace("obj.change();", ""), PEER),
        (HOST, PEER.replace("start()", "other()")),
        (HOST, PEER.replace("pool.allocate()", "other.allocate()")),
        (HOST, PEER.replace("connect()", "otherPool()")),
        (HOST, HOST),
    ],
)
def test_no_motion_without_an_independent_factory_and_matching_order(host, peer):
    assert not routes(host, peer)


def test_import_paths_are_resolved_in_each_source():
    host = "import { start } from '/app/core/index.ts';\n" + HOST
    peer = "import { start } from './core';\n" + PEER
    assert routes(host, peer)
    assert not routes(host, peer.replace("./core", "./other"))
