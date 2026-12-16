"""Count normalized word spans copied in provider traces, not cognitive operations."""

import argparse
import re
from collections import defaultdict
from pathlib import Path
from statistics import mean

from report import ARMS, BASE, ROOT, save

from eviweave.artifacts import read_json


def words(text):
    return re.findall(r"\w+", text.casefold())


def windows(tokens, n):
    for i in range(len(tokens) - n + 1):
        yield i, tuple(tokens[i : i + n])


def exclusive(parts, n):
    sources = defaultdict(set)
    for name, text in parts:
        for _, gram in windows(words(text), n):
            sources[gram].add(name)
    return {g: next(iter(ids)) for g, ids in sources.items() if len(ids) == 1}


def overlap(sources, content, n):
    covered = defaultdict(set)
    tokens = words(content)
    for i, key in windows(tokens, n):
        if key in sources:
            covered[sources[key]].update(range(i, i + n))
    return dict(
        words=len(tokens),
        **{k: len(covered[k]) for k in ("request", "uses", "guidance", "system")},
    )


def panel(src, sid):
    def get(arm):
        return read_json(src / "requests" / sid / arm / "request.json")["messages"][1][
            "content"
        ]

    pair = get("pair")
    user, program = pair.split("Destination: ", 1)
    a = get("prose").removeprefix(pair + "\n\nSTATIC MATCH\n")
    b = get("card").removeprefix(pair + "\n\nSTATIC MATCH\n")
    c = get("delta").removeprefix(pair + "\n\nSTATIC MATCH\n")
    assert b == get("local").split("\n\nSTATIC MATCH\n")[-1]
    assert get("card").endswith(get("local"))
    keep, move, readout = b.splitlines()
    assert a == " ".join(
        [
            keep.removeprefix("KEEP  "),
            move.removeprefix("CHANGE  "),
            readout.removeprefix("READ  "),
        ]
    )
    return [
        ("request", user.removeprefix("PUBLIC REQUEST\n")),
        ("uses", program),
        ("guidance", a),
        ("guidance", b),
        ("guidance", c),
    ]


def body_reuse(src):
    """Find word spans traceable to A/B beyond all other supplied texts."""
    protocol = read_json(src / "protocol.json")
    for sid in protocol["cards"]:
        parts = panel(src, sid)
        dest, blocks = parts[1][1].split("\n\nA /", 1)
        a, remaining = blocks.split("\n\nB /", 1)
        b, _, note = remaining.partition("\n\nRUNNER NOTE\n")
        fragments = [x.split("\n", 1)[1] for x in (a, b)]
        other = [text for name, text in parts if name != "uses"] + [
            protocol["system"],
            dest,
            note,
        ]
        for n in (5, 8, 12):
            exclude = {k for s in other for _, k in windows(words(s), n)}
            left, right = [
                {k for _, k in windows(words(s), n)} - exclude for s in fragments
            ]
            for arm in ARMS:
                d = src / "requests" / sid / arm
                if not read_json(d / "trial.json")["ok"]:
                    continue
                tokens = words(read_json(d / "parsed.json")["body"])
                matches = [
                    (i, k) for i, k in windows(tokens, n) if k in left or k in right
                ]
                yield {
                    "case": sid,
                    "repeat": protocol["rep"],
                    "arm": arm,
                    "n": n,
                    "length": len(tokens),
                    "covered": len({j for i, _ in matches for j in range(i, i + n)}),
                    "only_A": int(any(k not in right for _, k in matches)),
                    "only_B": int(any(k not in left for _, k in matches)),
                    "both": int(any(k in left and k in right for _, k in matches)),
                    "example_A": " ".join(
                        next((k for _, k in matches if k not in right), ())
                    ),
                    "example_B": " ".join(
                        next((k for _, k in matches if k not in left), ())
                    ),
                    "example_shared": " ".join(
                        next((k for _, k in matches if k in left and k in right), ())
                    ),
                }


def compute(src):
    protocol = read_json(src / "protocol.json")
    for sid in protocol["cards"]:
        parts = panel(src, sid) + [("system", protocol["system"])]
        for n in (5, 8, 12):
            table = exclusive(parts, n)
            for arm in ARMS:
                p = src / "requests" / sid / arm / "response.json"
                if p.exists():
                    text = read_json(p)["choices"][0]["message"]["reasoning_content"]
                    yield dict(
                        case=sid,
                        repeat=protocol["rep"],
                        arm=arm,
                        n=n,
                        **overlap(table, text, n),
                    )


def main(out, reps):
    rows = [r for i in range(1, reps + 1) for r in compute(ROOT / f"{BASE}gen_r{i:02}")]
    totals = []
    for n in (5, 8, 12):
        for arm in ARMS:
            part = [x for x in rows if x["arm"] == arm and x["n"] == n]
            totals.append(
                dict(
                    n=n,
                    arm=arm,
                    samples=len(part),
                    **{
                        k: round(mean(x[k] for x in part), 1)
                        for k in ("words", "request", "uses", "guidance", "system")
                    },
                )
            )
    out.mkdir()
    save(out / "overlap.tsv", rows)
    save(out / "means.tsv", totals)
    save(
        out / "reuse.tsv",
        [
            r
            for i in range(1, reps + 1)
            for r in body_reuse(ROOT / f"{BASE}gen_r{i:02}")
        ],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--repeats", type=int, choices=(1, 2), default=2)
    args = p.parse_args()
    main(args.out, args.repeats)
