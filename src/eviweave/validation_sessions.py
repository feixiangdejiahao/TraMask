"""Retain an invocation together with its literal input, even across languages."""

import ast
import re
from hashlib import sha256
from pathlib import PurePosixPath

from .anchors import SUFFIXES
from .material_io import content_digest
from .shell import heredocs, invocation_signal
from .validation_materials import _python_write_targets

_WRITE = re.compile(r"(?:^|\s)cat\s+[^|;\n]*?(?<![>])>(?!>)\s*['\"]?([^\s<>&;'\"|]+)")


def fragment(sid, source, name, kind, spans, *, actions=()):
    raw = source["text"].encode()
    return {
        "id": content_digest((sid, spans, kind)),
        "path": source["path"],
        "source": sid,
        "sha256": source["sha256"],
        "name": name,
        "kind": kind,
        "basis": kind,
        "ranges": spans,
        "body_range": spans[-1],
        "text": "\n".join(raw[i:j].decode() for i, j in spans),
        "support_sources": [sid],
        "parts": [],
        "carrier_ids": [],
        "execution_actions": list(actions),
        "execution_refs": [],
        "agent_eligible": False,
    }


def _consumes(path, tail):
    # A direct invocation of this path, or a test discovery root for a data file.
    for cmd in re.split(r"[;|&\n()]+", tail):
        argv = re.findall(r"[\w./+-]+", cmd)
        if not argv:
            continue
        if argv[0] == "nohup":
            argv = argv[1:]
        if not argv:
            continue
        if (
            invocation_signal(argv) or argv[0] in {"npx", "pnpm", "yarn", "bunx"}
        ) and any(PurePosixPath(w) == path for w in argv[1:]):
            return True
        if argv[:2] == ["cargo", "run"] and path == PurePosixPath("src/main.rs"):
            return True
        if path.suffix not in SUFFIXES and invocation_signal(argv):
            for token in argv[1:]:
                parent = PurePosixPath(token.removesuffix("/..."))
                if parent.parts and parent in path.parents:
                    return True
    return False


def sessions(actions, sources, programs):
    """Recover a single literal invocation as validation material. A command is evidence of intent, not its result."""
    seen = set()
    snippets = {p["text"].strip() for p in programs}
    tests = {
        p["path"].removeprefix("/app/")
        for p in programs
        if p["kind"] in {"formal_test", "repository_test", "registration_unknown"}
    }
    for action in actions:
        cmd = action["command"]
        if "<<" not in cmd:
            continue
        docs = heredocs(cmd)
        if not docs or not all(d["terminated"] for d in docs):
            continue
        headers = [
            _WRITE.search(cmd[d["header_start"] : d["header_end"]]) for d in docs
        ]
        if not all(headers):
            continue
        paths = [PurePosixPath(h[1]) for h in headers]
        tail = cmd[docs[-1]["end"] :]
        if not _consumes(paths[-1], tail):
            continue
        # Extra input belongs only to a driver referring to it or its directory.
        if not all(
            str(p) in docs[-1]["body"]
            or (p.parent.parts and str(p.parent) in docs[-1]["body"])
            for p in paths[:-1]
        ):
            continue
        driver = docs[-1]["body"]
        if (
            str(paths[-1]).removeprefix("/app/") in tests
            or len(docs) == 1
            and driver.strip() in snippets
        ):
            continue
        if paths[-1].suffix == ".py":
            try:
                tree = ast.parse(driver)
            except SyntaxError:
                # Not a Python driver, e.g. an intentionally invalid parser input.
                tree = None
            if tree and any(
                p and PurePosixPath(p).suffix in SUFFIXES
                for p in _python_write_targets(tree, "/app")
            ):
                continue
        digest = sha256(cmd.encode()).hexdigest()
        if digest in seen:
            continue
        seen.add(digest)
        sid = "invocation:" + digest
        source = {
            "path": f"<{action['id']}>.sh",
            "text": cmd,
            "sha256": digest,
            "origin": "validation_invocation",
            "execution_refs": [],
        }
        sources[sid] = source
        p = fragment(
            sid,
            source,
            str(paths[-1]),
            "validation_invocation",
            [[0, len(cmd.encode())]],
            actions=[action["id"]],
        )
        p["agent_eligible"] = True
        yield p
