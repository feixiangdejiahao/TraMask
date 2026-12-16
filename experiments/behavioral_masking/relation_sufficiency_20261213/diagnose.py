"""Four post-hoc counterfactuals for audit only. Never used by generation or scoring."""

import argparse
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.relation_sufficiency_20261213.replay import run


def diagnose(gen, out):
    edits = {
        ("S014", 2): [
            ("let retainedSignal;", "let retainedSignal; const calls = [];"),
            (
                "const resolver = async (search, opts) => {",
                "const resolver = async (search, opts) => { calls.push(search);",
            ),
            (
                "instance.filteredOptions;",
                "const before = { options: instance.filteredOptions, loading: instance.loading, calls: [...calls], aborted: retainedSignal?.aborted };",
            ),
            (
                "value: aborted }",
                "value: {before, calls, aborted, loading: instance.loading, latestIsOld: signal === retainedSignal} }",
            ),
        ],
        ("S020", 2): [
            ("buildHandler = () =>", "buildHandler = (plain: boolean) =>"),
            (
                "return Stream.make(new EventA({ value }))",
                "return plain ? new EventA({ value }) : Stream.make(new EventA({ value }))",
            ),
            ("built = buildHandler()", "built = buildHandler(input === 'transferred')"),
        ],
        ("S030", 1): [
            (
                "content=malformed,",
                "stream=IteratorByteStream(malformed[i:i+3] for i in range(0, len(malformed), 3)),",
            ),
        ],
        ("S038", 5): [
            (
                "resetContext()\n      logic.mount()",
                "resetContext({ atomicSelectors: true, createStore: true })\n      logic.mount()",
            ),
        ],
    }
    probes = []
    frozen = read_json(gen / "frozen.json")
    for (case, p), changes in edits.items():
        (trial,) = [
            r
            for r in frozen
            if (r["case"], r["rank"], r["arm"]) == (case, p, "relation")
        ]
        code = trial["code"]
        for a, b in changes:
            if code.count(a) != 1:
                raise ValueError((case, a))
            code = code.replace(a, b)
        probes.append({**trial, "arm": "diagnosis", "code": code})
    out.mkdir(parents=True)
    write_json(
        out / "edits.json",
        {
            "source": str(gen),
            "edits": [
                {"case": s, "rank": p, "changes": v} for (s, p), v in edits.items()
            ],
        },
    )
    write_json(out / "frozen.json", probes)
    run(out, out / "execution", workers=4)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("primary", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    diagnose(args.primary, args.out)
