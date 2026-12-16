"""A lifetime hypothesis needs the same field on one lexical receiver."""

from eviweave.field_lifetimes import replacement_paths


def analyze(text, suffix="ts"):
    path = f"lib/queue.{suffix}"
    return replacement_paths(
        [{"path": path, "kind": "implementation_change"}],
        [("/app/" + path, text.encode())],
    )


QUEUE = """class Queue {
    start() { this.flush(); this.cursor = create(); }
    finish() { once(() => { this.cursor = null; }); }
    flush() { this.cursor?.close(); }
}"""


def test_two_uses_can_be_separated_by_an_independent_release():
    (row,), issues = analyze(QUEUE)
    assert not issues
    assert row["old_use"] == "flush L4 this.cursor?.close()"
    assert row["clear"] == "finish L3 this.cursor = null"
    assert row["install"] == "start L2 this.cursor = create()"
    for other in (
        QUEUE.replace(
            "this.flush(); this.cursor = create();",
            "this.cursor = create(); this.flush();",
        ),
        QUEUE.replace("this.cursor = null", "this.other = null"),
        QUEUE.replace("this.cursor?.close", "other.cursor?.close"),
        QUEUE.replace("() =>", "function()"),
        QUEUE.replace("finish()", "} class Other { finish()"),
    ):
        assert analyze(other) == ([], [])


def test_direct_use_and_an_independent_clear_in_python():
    (row,), issues = analyze(
        """class Channel:
    def replace(self, value):
        self.item.finish()
        self.item = value
    def clear(self):
        self.item = None
""",
        "py",
    )
    assert row["old_use"].startswith("replace L3") and not issues
    paths, issues = analyze("class Queue { start( {}")
    assert not paths and issues[0]["reason"] == "parse error"
