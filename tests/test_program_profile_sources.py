"""Binding and source evidence invariants of the program-profile traversal."""

from eviweave.program_search import program_profile


def occurrence(path, source, api):
    profile = program_profile({"path": path, "text": source})
    (site,) = [op for op in profile["occurrences"] if op["api"] == api]
    consumers = [
        source.encode()[slice(*r["range"])].decode()
        for r in site["observations"]
        if r["kind"] == "consumer"
    ]
    return site, consumers


def test_result_survives_unrelated_writes_but_not_rebinding():
    source = """
    let unused = init();
    const packet = feed(decode(src), {code: 1, okay: true, msg: "中文"});
    unused = read();
    let alias = packet;
    other.set(unused);
    alias.consume();
    alias = fresh();
    alias.unrelated();
    """
    site, consumers = occurrence("client.ts", source, "feed")
    assert consumers == ["alias.consume()"]
    payload, options = site["input_sources"]
    ((api, start, end),) = payload["operation_ranges"]
    assert api == "decode" and source[start:end] == "decode(src)"
    assert {fact[1] for fact, _, _ in options["input_relations"]} == {
        "code",
        "okay",
        "msg",
    }


def test_go_result_written_through_a_preexisting_pointer_reaches_the_original_local():
    source = """package check
    func test() {
        var x int
        p := &x
        *p = read()
        consume(x)
    }
    """
    _, consumers = occurrence("client.go", source, "read")
    assert consumers == ["consume(x)"]
