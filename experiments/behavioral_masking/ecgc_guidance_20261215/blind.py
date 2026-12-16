"""Watch frozen probes and export only the candidate and its three execution receipts."""

import sys
import time
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json


def identity(row):
    return "".join(row["arms"]) + str(row["rep"])


def anonymous(row):
    return sha256((row["sid"] + "/" + identity(row)).encode()).hexdigest()[:10]


def observe(trial, out):
    todo = [r for r in read_json(trial / "plan.json") if not r["history"]]
    out.mkdir()
    while todo:
        for r in list(todo):
            sid = r["sid"]
            name = identity(r)
            loc = trial / "requests" / sid / name
            if not (loc / "frozen.json").is_file():
                continue
            info = read_json(loc / "trial.json")
            if info["ok"]:
                if not (loc / "run" / "summary.json").is_file():
                    continue
                obs = read_json(
                    loc
                    / "run"
                    / sid
                    / f"P{r['rank']}"
                    / str(r["rep"])
                    / name
                    / "observation.json"
                )
                program = read_json(loc / "parsed.json")
                info["program"] = {k: program[k] for k in ("imports", "body")}
                for label, value in obs.items():
                    log = value.pop("output")
                    if value["status"] != "ok" and log:
                        note = Path(log).read_text(errors="replace")
                        value["log"] = note[:1200] + note[1200:][-600:]
                    info[label] = value
            elif (loc / "http.json").is_file():
                info["http"] = read_json(loc / "http.json")["status"]
            write_json(out / sid / f"{anonymous(r)}.json", info)
            todo.remove(r)
        if todo:
            time.sleep(3)


if __name__ == "__main__":
    observe(*map(Path, sys.argv[1:]))
