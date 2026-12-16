"""Freeze exactly matching author responses independently of their former rank."""

from hashlib import sha256
from pathlib import Path
import argparse

from eviweave.artifacts import read_json, write_json
from eviweave.probe import wrap_stage3_atomic_test
from experiments.behavioral_masking.ecgc_20261215.author import inputs
from experiments.behavioral_masking.ecgc_20261215.evaluate import table


def freeze(panel, ranking, selection, out, batches):
    requests = {}
    for batch in batches:
        for key, item in read_json(batch / "batch.json")["mapping"].items():
            folder = batch / key
            content = (folder / "input.txt").read_bytes()
            requests.setdefault((item["case"], content), folder)
    rows, codes = [], []
    for (sid, rank), (system, evidence, dest, command) in inputs(
        panel, ranking, selection
    ):
        text = (system + "\n\n" + evidence).encode()
        folder = requests[sid, text]
        wrapped = wrap_stage3_atomic_test(
            read_json(folder / "program.json"), slot_dest=dest, slot_cmd=command
        )
        if not wrapped["ok"]:
            raise ValueError((sid, rank, wrapped["reason"]))
        code = wrapped["code"]
        codes.append(dict(case=sid, rank=rank, arm="guided", repeat=1, code=code))
        rows.append(
            dict(
                sid=sid,
                rank=rank,
                request=str(folder),
                input_sha256=sha256(text).hexdigest(),
                code_sha256=sha256(code.encode()).hexdigest(),
            )
        )
    out.mkdir()
    write_json(out / "frozen.json", codes)
    table(out / "requests.tsv", rows)
    print(len(rows), "full inputs matched")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for name in ("panel", "ranking", "selection", "out"):
        p.add_argument(name, type=Path)
    p.add_argument("batches", type=Path, nargs="+")
    freeze(**vars(p.parse_args()))
