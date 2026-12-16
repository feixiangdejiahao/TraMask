"""Behavioral checks for cross-use contrasts using the production parsers."""

from eviweave.behavior_paths import Uses
from eviweave.combination_guidance import writer_input
from eviweave.open_paths import request, resolve
from eviweave.path_selection import _fronts, _read_set, select
from tests.path_fixtures import call_sites, proposals


def test_collection_crosses_pipeline_and_resolves_local_alias():
    a = "const reader = factory(chain(decode(), post())); const stream = {tag: 1, samples: []}; const alias = stream; const r=consume(reader,alias); print(r);"
    b = "const other=factory(decode()); const r=consume(other,{tag: 9,samples:[{v:3}]}); print(r);"

    def joint(*uses):
        return [
            x
            for x in proposals(*uses)
            if x["path"]["edit"]["observer"] == "consume result"
        ]

    [row] = joint(a, b)
    assert row["path"]["edit"]["after"] == "{tag: 1, samples: [{v:3}]}"
    assert "post()" in row["keep"]
    assert not joint(a, b, a.replace("samples: []", "samples: [{v:11}]"))
    assert not joint(a, b.replace("{v:3}", "unbound"))
    assert not joint(a, b.replace("samples:", "unrelated:"))
    assert not joint(a, b.replace("consume", "log"))


def test_first_use_after_independent_declaration_with_shared_input():
    host = """const w=store(); const t=token(); const both=pair(t);
    const record=w.insert(t); const unseen=watch();
    const res=w.scan(unseen(both)); print(res);"""
    donor = """const w=store(); const t=token(); const both=pair(t);
    const fresh=watch(); const item=w.insert();
    const r=w.scan(fresh(both)); print(r);"""

    def moves(a, b):
        return [r for r in proposals(a, b) if r["path"]["slot"] == "creation order"]

    [row] = moves(host, donor)
    assert (
        "const unseen=watch(); immediately before const record=w.insert(t);"
        in row["variant"]
    )
    assert "first time" in row["read"]
    assert not moves(
        host, donor.replace("insert();", "insert(t);").replace("fresh", "unseen")
    )
    assert not moves(host.replace("watch();", "watch(record);"), donor)
    assert not moves(host.replace("insert(t);", "insert(t); mutate(w);"), donor)
    assert not moves(host.replace("insert(t);", "insert(other);"), donor)


def client():
    programs = [
        {
            "id": label,
            "name": "client",
            "kind": "direct_script",
            "text": text,
            "path": "/app/a.ts",
        }
        for label, text in [
            ("a", "const p = build(encode(1)); show(p); show(other);"),
            ("b", "const kit = build(encode(2)); show(kit);"),
        ]
    ]
    uses = [dict(p, label=f"U{i}") for i, p in enumerate(programs, 1)]
    uses.append(
        {
            "label": "D1",
            "name": "L2-3",
            "path": "/app/lib.ts",
            "kind": "implementation_change",
            "text": "// λ\nif (x == null) return a;",
        }
    )
    ws = {"indices": [0, 1], "neighbors": [], "uses": uses}
    prior = [
        {
            "A": "a",
            "B": "b",
            "source_relations": [],
            "context_differences": [
                {"target": "show", "operation": "encode", "ports": ["arg0"]}
            ],
        }
    ]
    return ws, programs, call_sites(programs), prior


def test_pair_requires_actual_input_reach_at_both_occurrences():
    index = Uses(*client(), "encode", {})
    _, anchors = request(index, "encode", [])
    one = {
        "target": "U1.3",
        "role": "arg0",
        "delta": {"before": "p", "after": "kit", "observer": "show result"},
        "source": "U2.3",
        "control": "use p",
        "keep": "maintain order",
        "variant": "change encoding",
        "read": "show once",
    }
    edit, _ = resolve(index, anchors, one)
    assert index.joins_at(edit) == [("encode", "show", "arg0")]
    edit, _ = resolve(
        index,
        anchors,
        dict(one, target="U1.4", delta=dict(one["delta"], before="other")),
    )
    assert index.joins_at(edit) == []
    assert isinstance(resolve(index, anchors, dict(one, source="U1.1")), str)
    assert isinstance(resolve(index, anchors, dict(one, support="U8.42")), str)


def test_contract_binding_anchors_utf8_and_locks_static_instructions():
    def run(ask=None):
        return select(*client(), "encode", [], observed={}, issues=[], ask=ask)

    frozen = run()

    def answer(system, text):
        assert "U1.3" in text and "D1.2" in text and "U2.3" in text
        one = {
            "target": "U1.3",
            "role": "arg0",
            "delta": {"before": "p", "after": "null", "observer": "show result"},
            "source": "D1.2",
            "support": "U2.3",
            "control": "use p",
            "keep": "keep owner",
            "variant": "pass an empty value",
            "read": "save output",
        }
        return {"selected": [one, one, dict(one, target="X9.1")]}

    bound = run(answer)
    assert bound[: len(frozen)] == frozen
    result = bound[len(frozen)]
    assert result["support"] == "U2"
    for witness in (False, True):
        _, body = writer_input(
            client()[0]["uses"], result, "test.ts", "jest", witness=witness
        )
        assert "C /app/a.ts client [U2]" in body and "build(encode(2))" in body
    assert result["citations"]["source"][0] == len("// λ\n".encode())
    assert "invalid" in bound[-2] and "invalid" in bound[-1]
    assert len(bound) <= 10


def test_no_arithmetic_trade_between_incomparable_evidence():
    left = frozenset(("a", "b"))
    right = frozenset(("c",))
    assert _fronts([left, right, left & right]) == {left: 0, right: 0, frozenset(): 1}
    assert _read_set("x.child") < _read_set("q.child.code")
    assert not _read_set("x.child") < _read_set("q.other.code")


def test_contract_separates_caller_from_guarded_operand_source():
    ws, programs, _, prior = client()
    snippet = """def build():
    x = load()
    ready = check()
    if ready:
        return consume(x or None)
    else:
        return skip(x or None)
"""
    ws["uses"][0].update(kind="source_declaration", text=snippet, path="/app/lib.py")
    programs[0].update(kind="source_declaration", text=snippet, path="/app/lib.py")
    index = Uses(ws, programs, call_sites(programs), prior, "consume", {})
    prompt, _ = request(index, "consume", [])
    assert "ONLY these fragments are runnable targets: U2." in prompt
    assert "U1.3 branch(2)=true | arg0 via 1" in prompt
    assert "U1.4 branch(2)=false | arg0 via 1" in prompt
