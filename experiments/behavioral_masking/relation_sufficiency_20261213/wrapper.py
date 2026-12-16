"""Post-hoc check of the wrapper required to make the reset contrast observable in S038."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.relation_sufficiency_20261213.replay import run


def contrast(diagnosis, out):
    (item,) = [r for r in read_json(diagnosis / "frozen.json") if r["case"] == "S038"]
    code = item["code"]
    start = code.index("const logic = kea({\n")
    end = code.index("\n      phase = 'operation'", start)
    host = "const logic = kea({ reducers: { value: ['x', {}] } })"
    if host not in code:
        raise ValueError("Missing original wrapper")
    new = (
        host[:-3]
        + ", selectors: { upper: [(s) => [s.value], (v) => v.toUpperCase()] } })"
    )
    enabled = "resetContext({ atomicSelectors: true, createStore: true })"
    items = []
    for k, s in [("reducer", host), ("selector", new)]:
        for flag in [True, False]:
            body = code[:start] + s + code[end:]
            if not flag:
                body = body.replace(
                    enabled,
                    enabled.replace("atomicSelectors: true", "atomicSelectors: false"),
                )
            items.append({**item, "code": body, "arm": f"{k}_{flag}"})
    out.mkdir(parents=True)
    write_json(out / "frozen.json", items)
    run(out, out / "execution", workers=4)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("diagnosis", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    contrast(args.diagnosis, args.out)
