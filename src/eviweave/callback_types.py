"""Check only the changed callback clients, against the delivered TypeScript.

A failed comparison is negative evidence only when a checked return becomes
incompatible with the same parameter and TypeScript diagnoses the change.
Unresolved types and unrelated errors never cause candidate deletion.
"""

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

from .artifacts import read_json
from .blobs import BlobStore


def _project(directory, snapshot, index, labels):
    """Expose directly imported workspaces to normal TypeScript resolution."""
    blobs = BlobStore(snapshot.parent.parent / "blobs")
    tree = {
        row["path"].removeprefix("/app/"): row["sha256"]
        for row in read_json(snapshot)["files"]
        if row["kind"] == "file"
    }
    imports = {
        node.child_by_field_name("source").text[1:-1].decode()
        for label in labels
        for node in index.roots[label].named_children
        if node.type == "import_statement" and not node.has_error
    }
    # Workspace links are normally installed by the package manager and are
    # absent in source snapshots. A name collision has no unique resolution.
    packages = {}
    roots_with_src = {f.partition("/src/")[0] + "/" for f in tree if "/src/" in f}
    for path, digest in tree.items():
        if not path.endswith("/package.json") or "/node_modules/" in "/" + path:
            continue
        root = path.removesuffix("package.json")
        if root not in roots_with_src:
            continue
        name = json.loads(blobs.read(digest)).get("name")
        if name and any(m == name or m.startswith(name + "/") for m in imports):
            packages[name] = root if name not in packages else None
    for name, root in packages.items():
        if root:
            link = directory / "node_modules" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(directory / root, target_is_directory=True)

    roots = tuple(r for r in packages.values() if r)
    relative = any(m.startswith(".") for m in imports)
    for path, digest in tree.items():
        if path not in {"package.json", "tsconfig.base.json", "tsconfig.json"}:
            if not relative and not path.startswith(roots):
                continue
            if not path.endswith((".ts", ".tsx", ".cts", ".mts", "/package.json")):
                continue
            if "node_modules/" in path:
                continue
        target = directory / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blobs.read(digest))


def _client(index, edit, i, directory):
    label = edit.at[0]
    source = index.raw[label]
    path = Path(index.uses[label]["path"].removeprefix("/app/"))
    a, b = edit.delta.span
    lo, hi = index.calls[edit.window[-1]]["range"]
    if b > lo or source[a:b] != edit.delta.before.encode():
        raise ValueError("Callback edit does not precede the selected reader")
    source = source[:lo] + edit.delta.observer.encode() + source[hi:]
    variant = source[:a] + edit.delta.after.encode() + source[b:]
    # tree-sitter uses UTF-8 bytes. The compiler indexes UTF-16 code units.
    position = len(source[:a].decode().encode("utf-16-le")) // 2
    files = []
    for phase, content in (("control", source), ("variant", variant)):
        client = path.with_suffix(f".evi-{i}-{phase}{path.suffix}")
        target = directory / client
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        files.append(str(client))
    return {"files": files, "position": position}


class CallbackCheck:
    """One batch per workspace. A check never executes the client's code."""

    def __init__(self, manifest=None, compiler=None):
        self.snapshot = (
            manifest.parent / "snapshots/submission.json" if manifest else None
        )
        self.compiler = compiler
        self.records = []

    def _batch(self, index, candidates):
        if not self.snapshot or not self.snapshot.is_file():
            return [{"status": "unknown", "reason": "missing_snapshot"}] * len(
                candidates
            )
        if not shutil.which("node"):
            return [{"status": "unknown", "reason": "missing_node"}] * len(candidates)
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _project(directory, self.snapshot, index, {e.at[0] for e in candidates})
            clients = [
                _client(index, e, i, directory) for i, e in enumerate(candidates)
            ]
            script = Path(__file__).with_suffix(".cjs").resolve()
            proc = subprocess.run(
                ["node", script, self.compiler or "typescript"],
                cwd=directory,
                input=json.dumps(clients),
                text=True,
                stdout=subprocess.PIPE,
                check=True,
            )
            return json.loads(proc.stdout)

    def __call__(self, index, candidates):
        typed, records = [], {}
        for e in candidates:
            path = Path(index.uses[e.at[0]]["path"])
            if path.suffix not in (".ts", ".tsx", ".cts", ".mts"):
                continue
            if path.is_absolute() and not path.is_relative_to("/app"):
                records[e] = {"status": "unknown", "reason": "outside_snapshot"}
            else:
                typed.append(e)
        if typed:
            records.update(zip(typed, self._batch(index, typed), strict=True))
        for e in candidates:
            record = records.get(e, {"status": "unknown", "reason": "untyped_source"})
            self.records.append(
                {"at": e.at, "donor": e.donor, "host": e.at[0], **record}
            )
            if record["status"] == "unknown":
                yield replace(
                    e, keep=e.keep + " Callback return compatibility is unverified."
                )
            elif record["status"] == "compatible":
                yield e
            elif record["status"] != "conflict":
                raise ValueError(record)
