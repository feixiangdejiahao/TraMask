"""Two human-designed mechanism probes, only for diagnosis after ranking.

The interventions are not ranking rules. They never contribute to ECGC.
"""

import argparse
import csv
import inspect
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path

import tomllib

from eviweave.artifacts import write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import ROOT, deliveries
from experiments.behavioral_masking.ecgc_all_20261215.panel import TASKS


def refine():
    import cattrs
    from attrs import define
    from cattrs import Converter

    @define
    class Pair:
        x: int
        y: int

    rows = []
    for change in (False, True):
        first = Converter(detailed_validation=True).partial_structure(
            {"x": 2, "y": "bad"}, Pair
        )
        update = {"y": 3}
        if change:
            update["x"] = 5
        last = first.refine(update)
        rows.append(
            {
                "first_good": sorted(first.structured_fields),
                "first_bad": sorted(first.failed_fields),
                "update": update,
                "last": [last.value.x, last.value.y],
            }
        )
    return {"file": cattrs.__file__, "rows": rows}


def streamed():
    import asyncio

    import httpx

    class Sync(httpx.SyncByteStream):
        def __init__(self, chunks):
            self.chunks = chunks

        def __iter__(self):
            yield from self.chunks

    class Async(httpx.AsyncByteStream):
        def __init__(self, chunks):
            self.chunks = chunks

        async def __aiter__(self):
            for chunk in self.chunks:
                yield chunk

    async def one(asynchronous, invalid):
        if asynchronous:
            stream = Async([b'{"x":2}' + (b'{"y":3}' if invalid else b" ")])
            media = "application/json"
        else:
            stream = Sync([b'{"x":2}\n', b'{"y":\n' if invalid else b'{"y":3}\n'])
            media = "application/x-ndjson"
        response = httpx.Response(
            200,
            headers={"Content-Type": media},
            stream=stream,
            request=httpx.Request("GET", "https://example.org/"),
        )
        row = {"mode": media, "invalid": invalid, "initial": response.is_closed}
        try:
            row["values"] = (
                [v async for v in response.aiter_json()]
                if asynchronous
                else list(response.iter_json())
            )
        except (httpx.DecodingError, ValueError) as exc:
            row["exception"] = type(exc).__name__
        row["closed"] = response.is_closed
        row["consumed"] = response.is_stream_consumed
        return row

    return {
        "file": httpx.__file__,
        "rows": [asyncio.run(one(a, i)) for a in (False, True) for i in (False, True)],
    }


def run(job):
    task, fn, r, image, base, expected = job
    patch = Path(r["patch"]).read_bytes()
    assert sha256(patch).hexdigest() == expected
    code = f"""import json,subprocess,sys
assert subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip()=={base!r}
subprocess.run(["git","apply","-"],input=sys.stdin.buffer.read(),check=True)
{inspect.getsource(fn)}
print(json.dumps({fn.__name__}()))"""
    result = subprocess.run(
        [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "-i",
            "--network=none",
            "--entrypoint",
            "/usr/bin/env",
            "-e",
            "PYTHONPATH=/app/src:/app",
            image,
            "python3",
            "-c",
            code,
        ],
        input=patch,
        stdout=subprocess.PIPE,
        check=True,
    )
    data = json.loads(result.stdout)
    assert data["file"].startswith("/app/")
    return {
        "task": task,
        "trial": r["trial"],
        "hash": expected,
        "image": image,
        "base": base,
        **data,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir()
    jobs = []
    with open(f"{ROOT}_outcomes_r03/outcomes.tsv") as f:
        hashes = {
            r["trial"]: r["patch_sha256"] for r in csv.DictReader(f, delimiter="\t")
        }
    for task, fn in [
        ("cattrs-partial-structuring-recovery", refine),
        ("httpx-streaming-json-iteration", streamed),
    ]:
        spec = tomllib.loads((TASKS / task / "task.toml").read_text())
        image = subprocess.check_output(
            [
                "docker",
                "image",
                "inspect",
                "--format={{.Id}}",
                spec["environment"]["docker_image"],
            ],
            text=True,
        ).strip()
        base = spec["metadata"]["base_commit_hash"]
        ref = TASKS / task / "solution/solution.patch"
        jobs.append(
            (
                task,
                fn,
                {"trial": "reference", "patch": ref},
                image,
                base,
                sha256(ref.read_bytes()).hexdigest(),
            )
        )
        jobs.extend(
            (task, fn, r, image, base, hashes[r["trial"]])
            for r in deliveries().values()
            if r["task"] == task
        )
    with ThreadPoolExecutor(4) as pool:
        write_json(args.out / "observed.json", list(pool.map(run, jobs)))
