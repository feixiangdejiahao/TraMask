"""Recover literal script entries lost at shell redirects and package launchers."""

from collections import defaultdict
from pathlib import PurePosixPath

from eviweave.anchors import parse_source
from eviweave.shell import (
    heredocs,
    interpreter_entry,
    resolve_path,
    segments,
    shell_words,
    unwrap,
)


def launch_paths(actions):
    packages, files = defaultdict(set), defaultdict(set)
    for action in actions:
        command = action["command"]
        cwd = "/app"
        for seg in segments(command, heredocs(command)):
            try:
                argv = unwrap(
                    [token for token, _ in shell_words(seg["text"], header_only=True)]
                )
            except ValueError:
                # The input adapter records lexical errors in the trial's issues.
                continue
            if not argv:
                continue
            if argv[0] == "cd":
                cwd = resolve_path(argv[1], cwd) if len(argv) == 2 and cwd else None
                continue
            if not cwd:
                continue
            if (
                argv[:2] == ["go", "run"]
                and len(argv) > 2
                and not argv[2].startswith("-")
            ):
                packages[resolve_path(argv[2], cwd)].add(action["id"])
            if argv[0] in {"pnpm", "npm", "yarn"} and argv[1:2] == ["exec"]:
                argv = argv[2:]
            if argv[:2] in (["bun", "run"], ["deno", "run"]):
                argv = [argv[0], *argv[2:]]
            if argv and PurePosixPath(argv[0]).name in {
                "bun",
                "deno",
                "node",
                "nodejs",
                "ts-node",
                "tsx",
            }:
                role, path, _ = interpreter_entry(argv)
                if role == "file":
                    files[resolve_path(path, cwd)].add(action["id"])
    return packages, files


def supplement(versions, actions, identified):
    packages, files = launch_paths(actions)
    covered = {c["source"] for c in identified["candidates"]}
    covered.update(
        i["source"]
        for i in identified["issues"]
        if i["reason"] == "editor_supplies_validation_code"
    )
    added = []
    for s in versions:
        if s["id"] in covered or s["kind"] == "submitted":
            continue
        if s["kind"] == "inline_script":
            mentions = [s["creator"]]
            basis = "literal_interpreter_body"
        else:
            path = PurePosixPath(s["path"])
            eligible = set(s["consumed_actions"])
            mentions = eligible & files[s["path"]]
            basis = "literal_script_argument"
            if path.suffix == ".go" and eligible & packages[str(path.parent)]:
                tree = parse_source(s["path"], s["raw"])
                if any(
                    u["kind"] == "function" and u["name"] == "main"
                    for u in tree["units"]
                ):
                    mentions = eligible & packages[str(path.parent)]
                    basis = "literal_package_main"
            if not mentions:
                continue
        added.append(
            {
                "source": s["id"],
                "name": "<program>",
                "start": 0,
                "end": len(s["raw"]),
                "kind": "direct_script",
                "execution_actions": sorted(mentions),
                "basis": basis,
            }
        )
    return added
