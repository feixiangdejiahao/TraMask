import shutil
import subprocess
from hashlib import sha256

import pytest

from eviweave.javascript_combinations import javascript_combinations


def test_imported_receiver_uses_caller_binding_and_exported_implementation():
    if (
        not shutil.which("node")
        or subprocess.run(
            ["node", "-e", "require.resolve('typescript')"],
            capture_output=True,
            check=False,
        ).returncode
    ):
        pytest.skip("Requires Node and the TypeScript dependency in package.json")

    code = {
        "counter": (
            "export class Counter { tick() { this.value = 1 } }\n"
            "export const shared = new Counter()"
        ),
        "probe": """// 🧪
import {Counter, shared, shared as peer} from "./counter.js"
shared.tick()
console.log(shared.value)
peer.tick()
function shadow(peer) { console.log(peer.value) }
const x = new Counter()
x.tick()
console.log(x.value)
""",
    }
    sources = {
        key: {
            "path": f"/app/{key}.ts",
            "text": text,
            "sha256": sha256(text.encode()).hexdigest(),
        }
        for key, text in code.items()
    }
    submitted = {s["path"]: s["sha256"] for s in sources.values()}
    raw = code["probe"].encode()
    program = dict(
        sources["probe"],
        id="run",
        source="probe",
        agent_eligible=True,
        kind="direct_script",
        body_range=[0, len(raw)],
        carrier_ids=[],
    )
    result, _ = javascript_combinations(
        [program], [], [program], sources, submitted, ""
    )
    (offer,), packets = result["declared_member"]
    assert "this.value = 1" in packets[offer["B"]]["text"]
    # The parameter shadows the import. Neither sharing the same export nor
    # observing the parameter should credit peer.tick() with a read.
    assert {link["local"] for link in offer["bindings"]} == {"shared", "x"}
    for link in offer["bindings"]:
        assert link["source"] == "probe" and link["owner_source"] == "counter"
        assert raw[slice(*link["local_binding"])].decode() == link["local"]
        (call,) = link["calls"]
        assert raw[slice(*call["range"])].decode() == f"{link['local']}.tick()"
