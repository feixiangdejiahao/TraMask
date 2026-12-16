"""Compare adjudication requests and token use on exactly the same source paths."""

import json
import sys
from pathlib import Path

from eviweave.artifacts import read_json as read
from experiments.behavioral_masking.construct_format_20261215.report import save


def compare(first, second, out):
    out.mkdir()
    rows = []
    assert {p.name for p in first.iterdir() if p.is_dir()} == {
        p.name for p in second.iterdir() if p.is_dir()
    }
    for path in sorted(first.iterdir()):
        if not path.is_dir():
            continue
        key = path.name
        old = read(path / "request.json")
        new = read(second / key / "request.json")
        assert {k: v for k, v in old.items() if k != "messages"} == {
            k: v for k, v in new.items() if k != "messages"
        }
        src, paths = old["messages"][1]["content"].split("\n\nLOCKED SOURCE PATHS\n")
        prefix, more = new["messages"][1]["content"].split("\n\nCLIENT ROLES\n")
        roles, current = more.split("\n\nLOCKED SOURCE PATHS\n")
        assert (src, paths) == (prefix, current)
        roles = json.loads(roles)
        for name, root in (("implicit", path), ("explicit", second / key)):
            usage = read(root / "usage.json")["usage"]
            result = read(root / "parsed.json")
            text = read(root / "response.json")["choices"][0]["message"][
                "reasoning_content"
            ]
            rows.append(
                {
                    "key": key,
                    "arm": name,
                    "roles": roles,
                    "choice": result,
                    "prompt": usage["prompt_tokens"],
                    "reasoning": usage["completion_tokens_details"]["reasoning_tokens"],
                    "total": usage["total_tokens"],
                    "seconds": read(root / "http.json")["seconds"],
                    "reasoning_chars": len(text),
                    "directory": str(root.resolve().relative_to(Path.cwd())),
                }
            )
    save(out / "roles.tsv", rows)


if __name__ == "__main__":
    compare(*map(Path, sys.argv[1:]))
