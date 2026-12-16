"""Read ordinary repository tests for a separate retrieval-domain sensitivity check."""

import argparse
import gzip
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.anchors import SUFFIXES
from experiments.behavioral_masking.condition_selection_20261214.domain import (
    TRIALS,
    cases,
    read,
)
from experiments.behavioral_masking.observation_ranking_20261214.trials import (
    INDEX_READER,
)

SCAN = (
    INDEX_READER.split("def main(request):")[0]
    + r"""
import re
r=json.load(sys.stdin)
head=git("rev-parse","HEAD").decode().strip()
assert head==r["base"]
names=sorted(path for path in paths("ls-tree","HEAD","-r","--name-only")
    if re.search(r"(^|[/_.-])(?:tests?|specs?)(?:[/_.-]|$)",path)
    and PurePosixPath(path).suffix in r["extensions"]
    and not set(PurePosixPath(path).parts)&{".venv","node_modules","vendor","dist","build"})
raw=git("cat-file","--batch",data=b"".join(("HEAD:"+p+"\n").encode()for p in names))
offset=0
files={}
errors={}
for p in names:
    end=raw.index(b"\n",offset)
    _,kind,size=raw[offset:end].split()
    begin=end+1
    offset=begin+int(size)+1
    if kind==b"blob":
        content=raw[begin:offset-1]
        try:
            files["/app/"+p]=content.decode()
        except UnicodeDecodeError as e:
            errors[p]=str(e)
print(json.dumps(dict(head=head,files=files,errors=errors),ensure_ascii=False))
"""
)


def collect(args):
    case, out = args
    d = read(TRIALS / case["model"] / (case["trial"] + ".json.gz"))
    res = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull=never",
            "-i",
            "--entrypoint",
            "python3",
            "-w",
            "/app",
            d["image"],
            "-I",
            "-c",
            SCAN,
        ],
        input=json.dumps(
            {"base": d["state"]["base"], "extensions": sorted(SUFFIXES)}
        ).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=180,
    )
    data = json.loads(res.stdout)
    with gzip.open(out / (case["task"] + ".json.gz"), "xb", compresslevel=1) as fp:
        fp.write(res.stdout)
    return case["task"], len(data["files"]), len(data["errors"])


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    a = p.parse_args()
    a.out.mkdir()
    tasks = {r["task"]: r for r in cases()}
    with ThreadPoolExecutor(6) as pool:
        for row in pool.map(collect, ((c, a.out) for c in tasks.values())):
            print(*row, flush=True)
