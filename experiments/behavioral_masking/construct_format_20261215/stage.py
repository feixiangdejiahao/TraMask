"""Freeze each complete five-way panel, replay the exact code, then export masked observations."""

import argparse
import time
from pathlib import Path

from execute import run

from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test
from research.v6_host_graft_20261206.case_inputs import load_delivered_only_context


def stage(sid, group, source, out):
    folder = out / sid
    folder.mkdir()
    slot = load_delivered_only_context([sid])[sid]["__delivered_slot__"]
    programs = []
    masked = {}
    for arm, name in group:
        d = source / "requests" / sid / arm
        trial = read_json(d / "trial.json")
        if not trial["ok"]:
            masked[name] = {"error": trial["reason"]}
            continue
        data = read_json(d / "parsed.json")
        result = wrap_stage3_atomic_test(
            data, slot_dest=slot["files"][0]["destination"], slot_cmd=slot["command"]
        )
        programs.append(
            {
                "case": sid,
                "rank": 1,
                "repeat": trial["repeat"],
                "arm": name,
                "code": result["code"],
            }
        )
        masked[name] = {"program": {k: data[k] for k in ("imports", "body")}}
    programs.sort(key=lambda r: r["arm"])
    write_json(folder / "frozen.json", programs)
    run(folder, folder / "run", workers=8)
    for item in programs:
        label = item["arm"]
        loc = folder / "run" / sid / "P1" / str(item["repeat"]) / label
        obs = read_json(loc / "observation.json")
        for value in obs.values():
            path = value.pop("output")
            if value["status"] != "ok" and path:
                s = Path(path).read_text(errors="replace")
                value["log"] = s[:1300] + s[1300:][-800:]
        masked[label].update(obs)
    write_json(out / "blind" / f"{sid}.json", dict(sorted(masked.items())))
    return programs


def pipeline(source, out):
    protocol = read_json(source / "protocol.json")
    jobs = {}
    for sid, arm, name in protocol["order"]:
        jobs.setdefault(sid, []).append((arm, name))
    out.mkdir()
    frozen = []
    while jobs:
        ready = [
            sid
            for sid, g in jobs.items()
            if all(
                (source / "requests" / sid / arm / "trial.json").exists()
                for arm, _ in g
            )
        ]
        if not ready:
            time.sleep(2)
        for sid in ready:
            frozen.extend(stage(sid, jobs.pop(sid), source, out))
            print("ready", sid, flush=True)
    while not (source / "frozen.json").exists():
        time.sleep(1)
    if sorted(frozen, key=lambda r: (r["case"], r["arm"])) != read_json(
        source / "frozen.json"
    ):
        raise ValueError("different code during replay")
    write_json(out / "checked.json", {"same_code": True, "probes": len(frozen)})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("gen", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    pipeline(args.gen, args.out)
