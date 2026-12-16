"""One sequential contract pass on the frozen requests of a single domain."""

import sys
import time
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json


def run(panel, out, cases):
    paths = (
        [panel / key / "question.json" for key in cases]
        if cases
        else sorted(panel.glob("*/question.json"))
    )
    out.mkdir()
    status = {}
    for i, path in enumerate(paths):
        if i:
            time.sleep(18)
        q = read_json(path)
        key = path.parent.name
        dest = out / key
        start = time.monotonic()
        try:
            llm.complete(
                q["system"],
                q["text"],
                dest,
                root=Path.cwd(),
                model=llm.XMCP_FLASH,
                timeout=600,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429:
                raise
            status[key] = 429
        else:
            status[key] = 200
        print(key, status[key], round(time.monotonic() - start, 1), flush=True)
    write_json(out / "summary.json", status)


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
