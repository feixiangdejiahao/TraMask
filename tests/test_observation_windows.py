"""A transferred read needs a live receiver and a comparable later checkpoint."""

from tests.path_fixtures import proposals

HOST = """item = open_job()
item.begin()
print(item.busy)
item.finish()
print(item.busy)"""
PEER = """other = open_job()
other.begin()
other.finish()
print(other.busy, other.notice)"""


def observe(host=HOST, peer=PEER, suffix="py"):
    return [
        r
        for r in proposals(host, peer, suffix=suffix, issue="Job notice")
        if r["path"]["slot"] == "observe notice"
    ]


def test_migrate_a_field_across_a_receiver_action():
    (row,) = observe()
    assert "item.finish()" in row["variant"]
    assert "other.notice" in row["control"]
    assert "item.notice" in row["read"]
    assert row["path"]["edit"]["span"] == (HOST.index("print"),) * 2
    assert [p["api"] for p in row["path"]["window"]] == ["open_job", "finish"]


def test_progress_boundary_requires_equivalent_operations_and_unseen_field():
    assert not observe(HOST.replace("item.busy", "item.busy,item.notice"))
    assert not observe(
        HOST.replace("item.finish()", "item = open_job()\nitem.finish()")
    )
    assert not observe(HOST.replace("item.finish()", "if flag:\n    item.finish()"))
    assert not observe(peer=PEER.replace("other.finish()", "other.abort()"))
    assert not observe(peer=PEER.replace("other.busy, ", ""))
    assert not observe(
        peer=PEER.replace("other.finish()", "print(other.notice)\nother.finish()")
    )


def test_wait_and_read_on_original_subject_before_another_step():
    host = """const x = open();
    x.start();
    await settle();
    print(x.busy);
    await turn();
    await settle();
    print(x.busy);"""
    peer = """const y = open();
    y.start();
    await settle();
    await turn();
    await settle();
    print(y.busy, y.notice);"""
    (r,) = observe(host, peer, "ts")
    assert "await turn()" in r["variant"]
    assert "x.notice" in r["read"]
    assert not observe(host, peer.replace("await turn()", "await unrelated()"), "ts")


def test_existing_joint_read_must_use_the_same_schedule_and_inputs():
    prior = HOST.replace("item.busy", "item.busy, item.notice").replace("item", "obj")

    def transfers(observed):
        return [
            r
            for r in proposals(HOST, PEER, observed, issue="Job notice", suffix="py")
            if r["path"]["slot"] == "observe notice"
        ]

    assert not transfers(prior)
    assert transfers(prior.replace("open_job()", "open_job(3)"))
    assert transfers(prior.replace("begin()", "begin(3)"))
    assert transfers(prior.replace("finish()", "finish(3)"))
    assert transfers(prior.replace(", obj.notice", "", 1))
