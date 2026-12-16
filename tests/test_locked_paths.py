"""Check the production budget and contract boundary using real parsed uses."""

from eviweave.path_selection import select
from tests.path_fixtures import call_sites, proposals
from tests.test_lifetime_paths import SOURCE


def test_different_option_coordinates_get_a_turn_before_repeated_modes():
    host = 'show(render("long",{tint:"ink", scale:1}));'
    others = [f'render("other",{{tint:"ink{i}", scale:1}});' for i in range(15)]
    others.append('render("other",{tint:"ink",scale:4});')
    rows = proposals(host, *others, issue="render tint scale")
    assert [row["rank"] for row in rows] == list(range(1, 11))
    assert {row["path"]["slot"] for row in rows[:2]} == {"tint", "scale"}
    assert len({row["path"]["edit"]["after"] for row in rows}) == 10


def test_live_request_cannot_erase_or_replace_an_executable_route():
    a = """const saved=[]
const desk=new Desk()
desk.replace(view=>{saved.push(view);return new Promise(()=>{})})
desk.replace(view=>{saved.push(view);return Promise.resolve()})
console.log(saved[0].retired)
const item=build(1); const out=render(item); show(out.name);
"""
    b = """const gate=deferred()
const desk=new Desk()
desk.replace(()=>gate.promise)
gate.resolve("ok")
build(2);
"""
    parts = [
        {
            "id": str(i),
            "text": text,
            "path": "/app/test.ts",
            "kind": "direct_script",
            "name": "client",
        }
        for i, text in enumerate((a, b))
    ]
    uses = [dict(p, label=key) for p, key in zip(parts, ("U1", "X1"), strict=True)]
    uses.append(
        {
            "kind": "implementation_change",
            "label": "D1",
            "path": "ticket.js",
            "name": "Desk",
            "text": SOURCE,
        }
    )
    ws = {"uses": uses, "indices": [0], "neighbors": [1]}
    requests = []

    def overwrite(system, prompt):
        requests.append(prompt)
        return {"selected": [{"choose": "G1"}], "variant": "replace all"}

    def run(ask=None, sources=()):
        return select(
            ws,
            parts,
            call_sites(parts),
            [],
            "Should the new desk action release the previous ticket? render",
            sources,
            issues=[],
            observed={},
            ask=ask,
        )

    frozen = run()
    assert frozen and run(ask=overwrite) == frozen and not requests
    bound = run(ask=overwrite, sources=[("/app/ticket.js", SOURCE.encode())])
    assert len(requests) == 1
    assert bound[:-1] == frozen and "invalid" in bound[-1]
    assert bound[-1]["rank"] == len(frozen) + 1
