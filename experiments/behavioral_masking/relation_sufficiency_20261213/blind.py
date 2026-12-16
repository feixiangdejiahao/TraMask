"""Write paired programs and outcomes without revealing input condition or usage."""

import argparse
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.report import read_rows


def labels(key):
    arms = ["ab", "relation"]
    if sha256(key.encode()).digest()[0] % 2:
        arms.reverse()
    return dict(zip("XY", arms, strict=True))


def group_id(mode, sid, rank, rep):
    return f"{mode}-{sid}-P{rank}-{rep}"


def export(gen, run, out):
    info = read_json(gen / "protocol.json")
    out.mkdir(parents=True, exist_ok=True)
    errors = {
        (r["case"], int(r["rank"]), int(r["repeat"]), r["arm"]): r["error"]
        for r in read_rows(gen / "requests.tsv")
    }
    for item in info["pairs"]:
        sid, rank = item["case"], item["rank"]
        for rep in range(1, info["repeats"] + 1):
            key = group_id(info["mode"], sid, rank, rep)
            filename = out / f"{key}.json"
            if filename.exists():
                continue
            pair = {"match": item["match"]}
            for name, arm in labels(key).items():
                sub = Path(sid) / f"P{rank}" / str(rep) / arm
                if error := errors[sid, rank, rep, arm]:
                    pair[name] = {"error": error}
                    continue
                obs = run / sub / "observation.json"
                if not obs.is_file():
                    break
                record = read_json(obs)
                for value in record.values():
                    path = value.pop("output")
                    if value["status"] != "ok" and path:
                        data = Path(path).read_bytes().decode(errors="replace")
                        value["log"] = data[:900] + data[900:][-700:]
                pair[name] = {"program": read_json(gen / sub / "parsed.json"), **record}
            if "Y" in pair:
                write_json(filename, pair)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for k in ["gen", "run", "out"]:
        p.add_argument(k, type=Path)
    args = p.parse_args()
    export(args.gen, args.run, args.out)
