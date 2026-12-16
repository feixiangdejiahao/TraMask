"""A proposed return must not break a delivered, resolved callback type."""

import shutil
import subprocess

import pytest

from eviweave.artifacts import write_json
from eviweave.behavior_paths import Uses
from eviweave.blobs import BlobStore
from eviweave.callback_types import CallbackCheck
from eviweave.value_routes import value_routes
from tests.path_fixtures import call_sites
from tests.test_value_routes import PROVIDER, READER


def client(callback="() => Bundle.of(new Packet(data))"):
    source = (
        PROVIDER[: PROVIDER.index("const task")]
        + 'import { start, Bundle, Packet } from "./register.js";\n'
        + 'const data = "例🌕";\n'
        + f"const task = start({callback});\n"
        + PROVIDER[PROVIDER.index("const { send") :]
    )
    programs = [
        {
            "text": text,
            "path": f"/app/{i}.ts",
            "ranges": [[0, len(text.encode())]],
            "parts": [],
            "source": str(i),
            "id": str(i),
            "kind": "formal_test",
        }
        for i, text in enumerate((source, READER))
    ]
    workspace = {
        "indices": [0],
        "neighbors": [1],
        "uses": [dict(programs[0], label="U1"), dict(programs[1], label="X1")],
    }
    return Uses(workspace, programs, call_sites(programs), (), "", {})


def snapshot(folder, needed):
    store = BlobStore(folder / "blobs")
    store.create()
    module = """
    export class Packet { constructor(public text:string) {} }
    export const Bundle = { of: (item:Packet) => ({item}) };
    export declare function start(f:()=>REQUIRED): void;
    """.replace("REQUIRED", needed)
    digest = store.put(module.encode())
    write_json(
        folder / "snapshots/submission.json",
        {"files": [{"kind": "file", "path": "/app/register.ts", "sha256": digest}]},
    )
    return folder / "manifest.json"


def test_absent_snapshot_or_compiler_never_proves_or_excludes(tmp_path):
    index = client()
    checker = CallbackCheck()
    (edit,) = value_routes(index, checker)
    assert checker.records[0]["reason"] == "missing_snapshot"
    assert "unverified" in edit.keep
    assert [index.calls[at]["api"].split(".")[-1] for at in edit.window] == [
        "start",
        "register",
        "open",
        "send",
        "raw",
    ]
    missing = CallbackCheck(
        snapshot(tmp_path, "Packet"), compiler=tmp_path / "missing.js"
    )
    (same,) = value_routes(index, missing)
    assert same == edit
    assert missing.records[0]["reason"] == (
        "missing_compiler" if shutil.which("node") else "missing_node"
    )


@pytest.mark.parametrize(
    "required,status",
    [
        ("{ item:Packet }", "conflict"),
        ("{ item:Packet } | Packet", "compatible"),
        ("unknown", "unknown"),
        ("Packet", "unknown"),
    ],
)
def test_delivery_type_checks_both_callback_versions(tmp_path, required, status):
    if (
        not shutil.which("node")
        or subprocess.run(
            ["node", "-p", "require.resolve('typescript')"],
            capture_output=True,
            check=False,
        ).returncode
    ):
        pytest.skip("Set NODE_PATH to a TypeScript installation")
    checker = CallbackCheck(snapshot(tmp_path, required))
    kept = list(value_routes(client(), checker))
    (row,) = checker.records
    assert row["status"] == status
    assert bool(kept) == (status != "conflict")
    if status == "conflict":
        assert row["control"]["callbacks"][0]["assignable"]
        assert row["variant"]["callbacks"][0]["assignable"] is False
        assert row["variant"]["callbacks"][0]["errors"]


def test_external_client_has_no_project_relative_module_resolution(tmp_path):
    index = client()
    index.uses["U1"]["path"] = str(tmp_path / "client.ts")
    checker = CallbackCheck(snapshot(tmp_path / "project", "Packet"))
    (edit,) = value_routes(index, checker)
    assert checker.records[0]["reason"] == "outside_snapshot"
    assert "unverified" in edit.keep
    assert not list(tmp_path.glob("*.ts"))
