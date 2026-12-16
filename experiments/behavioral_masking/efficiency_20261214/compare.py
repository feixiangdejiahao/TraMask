"""Refuse to summarize a speedup if any published selection artifact changed."""

import argparse
from collections import Counter
from pathlib import Path

from eviweave.artifacts import read_json


def verify(before, after):
    def outputs(folder):
        data = {}
        for file in sorted((folder / "selection").iterdir()):
            if file.name == "summary.json":
                record = read_json(file)
                del record["output"]
                data[file.name] = record
            else:
                data[file.name] = file.read_bytes()
        return data

    a, b = (read_json(p / "timings.json") for p in (before, after))
    assert a["manifest"] == b["manifest"]
    old, new = map(outputs, (before, after))
    assert old.keys() == new.keys()
    for file in old:
        assert old[file] == new[file], (after, file)
    return a, b, new["summary.json"]


def compare(before, after):
    a, b, counts = verify(before, after)
    print("Equal outputs", counts)
    for key, group in a["inclusive"].items():
        left, right = group["cpu_s"], b["inclusive"][key]["cpu_s"]
        print(key, f"{left:.3f} -> {right:.3f} ({right / left - 1:+.1%})")
    for run in (a, b):
        print(
            "Peak MiB",
            round(run["peak_kib"] / 1024),
            "parses",
            sum(run["parses"].values()),
            "parse wall_s",
            round(sum(run["parse_wall_s"].values()), 2),
        )
    if (after / "samples.json").exists():
        samples = read_json(after / "samples.json")
        for target in ("search_program_pairs", "program_profile"):
            functions, lines = Counter(), Counter()
            n = 0
            for stack, count in samples.items():
                if " " + target + ":" in stack:
                    frames = stack.split(" <- ")
                    lines[frames[0]] += count
                    for fn in {f.split(":")[0] for f in frames}:
                        functions[fn] += count
                    n += count
            print(
                target,
                n,
                "inclusive",
                functions.most_common(20),
                "leaf",
                lines.most_common(15),
            )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("before", type=Path)
    cli.add_argument("after", type=Path)
    compare(**vars(cli.parse_args()))
