"""Reconstruct UTF-8 repository sources and examples from the same local submission index."""

import argparse
import gzip
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.usage_closure import TEXT_EXTENSIONS
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TRIALS,
    cases,
    read,
)
from experiments.behavioral_masking.observation_ranking_20261214.trials import (
    INDEX_READER,
)

SCRIPT = (
    INDEX_READER.split("def main(request):")[0]
    + r"""
request=json.load(sys.stdin)
head=git("rev-parse","HEAD").decode().strip()
assert head==request["base"]
git("read-tree","HEAD")
if request['patch']:
    git("apply", "--cached","--whitespace=nowarn","-",data=request['patch'].encode())
assert sorted(paths("diff","--no-renames","--name-only","--cached"))==request["changed"]
names=[]
for path in sorted(paths("ls-files")):
    p=PurePosixPath(path)
    if set(p.parts)&{'.git','.venv','node_modules','vendor','target','dist','build'}:
        continue
    if p.suffix.lower() in request["extensions"]:
        names.append(path)
raw=git("cat-file","--batch",data=b"".join((":"+p+"\n").encode() for p in names))
offset=0
files={}
errors={}
for p in names:
    end=raw.index(b"\n",offset)
    _,kind,size=raw[offset:end].split()
    begin=end+1
    offset=begin+int(size)+1
    if kind==b"blob":
        try:
            files["/app/"+p]=raw[begin:offset-1].decode()
        except UnicodeDecodeError as e:
            errors[p]=str(e)
print(json.dumps(dict(head=head,files=files,errors=errors),ensure_ascii=False))
"""
)


def collect(task):
    c, out = task
    d = read(TRIALS / c["model"] / (c["trial"] + ".json.gz"))
    state = d["state"]
    request = {
        "base": state["base"],
        "changed": state["changed"],
        "patch": Path(c["patch"]).read_bytes().decode(),
        "extensions": sorted(TEXT_EXTENSIONS),
    }
    run = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "-i",
            "--entrypoint",
            "python3",
            "-w",
            "/app",
            d["image"],
            "-I",
            "-c",
            SCRIPT,
        ],
        input=json.dumps(request).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=240,
    )
    data = json.loads(run.stdout)
    for p, s in state["files"].items():
        if p in data["files"]:
            assert data["files"][p] == s, (p, c["trial"])
    with gzip.open(out / (c["trial"] + ".json.gz"), "xb", compresslevel=1) as f:
        f.write(run.stdout)
    return c["trial"], len(data["files"]), len(run.stdout), len(data["errors"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("out", type=Path)
    a = cli.parse_args()
    a.out.mkdir()
    with ThreadPoolExecutor(6) as pool:
        for line in pool.map(collect, ((c, a.out) for c in cases())):
            print(*line, flush=True)
