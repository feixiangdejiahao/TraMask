"""Observation alignment through real call receipts and lexical definitions."""

from hashlib import sha256

import pytest

from eviweave.behavior_paths import Uses
from eviweave.event_routes import event_routes
from eviweave.role_alignment import syntax_key
from tests.path_fixtures import call_sites
from tests.test_event_routes import HOST, PEER


def pair(peer, *, host=HOST, suffix="ts", syntax=None):
    programs = []
    for name, text in (("U1", host), ("X1", peer)):
        if suffix == "py":
            text = text.replace("const ", "")
        raw = text.encode()
        digest = sha256(raw).hexdigest()
        programs.append(
            {
                "label": name,
                "path": f"/app/{name}.{suffix}",
                "text": text,
                "id": digest,
                "source": digest,
                "sha256": digest,
                "kind": "formal_test",
                "ranges": [[0, len(raw)]],
                "parts": [],
            }
        )
    workspace = {"indices": [0], "neighbors": [1], "uses": programs}
    index = Uses(
        workspace, programs, call_sites(programs), (), "", {}, syntax_key=syntax
    )
    assert not any(root.has_error for root in index.roots.values())
    return index


@pytest.mark.parametrize("suffix", ["ts", "py"])
@pytest.mark.parametrize("mode", ["order", "interval"])
def test_align_the_local_receiver_callable_and_value(suffix, mode):
    peer = (
        PEER.replace("key", "token")
        .replace("watch", "monitor")
        .replace("obj", "handle")
        .replace("pool", "db")
        .replace("monitor(token)", " monitor( token ) ")
    )
    index = pair(peer, suffix=suffix)
    assert not list(event_routes(index))
    (route,) = event_routes(index, align=mode)
    assert route.donor == ("X1", 6)
    assert "pool.query(watch(key))" in route.read
    assert "token" not in route.variant


@pytest.mark.parametrize("mode", ["order", "interval"])
@pytest.mark.parametrize(
    "before,after",
    [
        ("start()", "other()"),
        ("connect()", "connect(1)"),
        ("allocate()", "reserve()"),
        ("query(", "flush("),
        ("watch(key)", "watch(key + 1)"),
        ("watch(key)", "watch(free)"),
    ],
)
def test_distinct_origins_or_syntax_cannot_supply_the_order(before, after, mode):
    assert not list(event_routes(pair(PEER.replace(before, after)), align=mode))


@pytest.mark.parametrize("change", ["", "obj.update();"])
def test_order_evidence_does_not_imply_the_same_action(change):
    index = pair(PEER.replace("obj.change();", change))
    assert list(event_routes(index, align="order"))
    assert not list(event_routes(index, align="interval"))


def test_action_and_read_must_share_the_same_allocation():
    peer = PEER.replace("const obj", "const other = pool.allocate(); const obj")
    index = pair(peer.replace("watch(key)", "watch(other)"))
    assert list(event_routes(index, align="order"))
    assert not list(event_routes(index, align="interval"))


def test_a_different_intervening_action_cannot_suppress_the_contrast():
    peer = PEER.replace("obj.change()", "log(pool.query(watch(key))); obj.reset()")
    assert list(event_routes(pair(peer), align="order"))
    duplicate = peer.replace("reset", "change").replace("key", "token")
    for mode in ("order", "interval"):
        assert not list(event_routes(pair(duplicate), align=mode))


@pytest.mark.parametrize("suffix", ["ts", "py"])
@pytest.mark.parametrize("spacing", ["query( watch(key) )", "query(watch( key ))"])
def test_syntax_key_matches_one_reformatted_host_read(suffix, spacing):
    host = HOST.replace("query(watch(key))", spacing, 1)
    original = pair(PEER, host=host, suffix=suffix)
    assert not list(event_routes(original, align="interval"))
    index = pair(PEER, host=host, suffix=suffix, syntax=syntax_key)
    (route,) = event_routes(index, align="interval")
    assert index.call(route.window[-3]) == "pool." + spacing
    assert index.call(route.window[-2]) == "obj.change()"
    assert index.call(route.window[-1]) == "pool.query(watch(key))"


@pytest.mark.parametrize(
    "edit", ["key = pool.allocate();", "watch = start();", "pool = connect();"]
)
def test_syntax_key_preserves_invalidation_by_a_store(edit):
    host = (
        HOST.replace("const ", "let ")
        .replace("watch(key)", "watch( key )", 1)
        .replace("obj.change();", "obj.change(); " + edit)
    )
    index = pair(PEER, host=host, syntax=syntax_key)
    _, last = [at for at in index.by_api["query"] if at[0] == "U1"]
    assert index.events[last]["previous"] is None
    assert not list(event_routes(index, align="interval"))


@pytest.mark.parametrize(
    "value,other",
    [
        ('"a b"', '"a  b"'),
        ('"a b"', '"ab"'),
        (r'"a\nb"', r'"a\nc"'),
        (r'b"left\r\ntail"', r'b"right\r\ntail"'),
    ],
)
def test_literal_text_including_bytes_around_escapes_is_significant(value, other):
    first = f"watch(key, {value})"
    host = HOST.replace("watch(key)", first)
    peer = PEER.replace("watch(key)", first)

    def check(text, donor):
        index = pair(donor, host=text, syntax=syntax_key, suffix="py")
        return list(event_routes(index, align="interval"))

    assert check(host, peer)
    assert not check(host.replace(value, other, 1), peer)
    assert not check(host, peer.replace(value, other))
