"""Read the named DeepSWE base and patched Git blobs inside the original image."""

import json
import subprocess
import sys
from pathlib import PurePosixPath


def git(*args, data=None):
    return subprocess.run(
        ["git", "-c", "safe.directory=/app", *args],
        input=data,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout


def paths(*args):
    return set(git(*args, "-z").decode().rstrip("\0").split("\0")) - {""}


def blobs(prefix, names):
    if not names:
        return {}
    raw = git(
        "cat-file",
        "--batch",
        data=b"".join((prefix + p + "\n").encode() for p in names),
    )
    offset, data = 0, {}
    for name in names:
        pos = raw.index(b"\n", offset)
        _sha, kind, size = raw[offset:pos].split()
        assert kind == b"blob"
        offset = pos + 1
        data["/app/" + name] = raw[offset : offset + int(size)].decode()
        offset += int(size) + 1
    return data


def main(request):
    head = git("rev-parse", "HEAD").decode().strip()
    if not head.startswith(request["base"]):
        raise ValueError("base revision mismatch")
    git("read-tree", "HEAD")
    before = paths("ls-files")
    patch = request["patch"]
    if patch:
        check = subprocess.run(
            [
                "git",
                "-c",
                "safe.directory=/app",
                "apply",
                "--cached",
                "--whitespace=nowarn",
                "-",
            ],
            input=patch.encode(),
            stderr=subprocess.PIPE,
            check=False,
        )
        if check.returncode:
            return {"base": head, "patch_error": check.stderr.decode()}
    changed = paths("diff", "--no-renames", "--name-only", "--cached")
    after = paths("ls-files")
    names = {
        path
        for path in after & (changed | set(request["named"]))
        if PurePosixPath(path).suffix in request["extensions"]
        and not set(PurePosixPath(path).parts) & {".venv", "node_modules"}
    }
    return {
        "base": head,
        "changed": sorted(changed),
        "files": blobs(":", sorted(names)),
        "initial": blobs("HEAD:", sorted(names & before & changed)),
    }


if __name__ == "__main__":
    print(json.dumps(main(json.load(sys.stdin)), ensure_ascii=False))
