"""Hide arm labels and costs from proposal review."""

import argparse
import hashlib
from pathlib import Path

from eviweave.artifacts import read_json


def arm_labels(sid):
    arms = ["open", "menu"]
    if hashlib.sha256(sid.encode()).digest()[0] % 2:
        arms.reverse()
    return dict(zip("XY", arms, strict=True))


def views(run, out):
    out.mkdir(parents=True, exist_ok=True)
    for sid in read_json(run / "protocol.json")["cases"]:
        dest = out / f"{sid}.txt"
        if dest.exists() or not all(
            (run / sid / arm / "parsed.json").is_file()
            for arm in arm_labels(sid).values()
        ):
            continue
        lines = []
        for label, arm in arm_labels(sid).items():
            for i, row in enumerate(
                read_json(run / sid / arm / "parsed.json")["uses"], 1
            ):
                lines.append(
                    f"{label}{i}  "
                    + " | ".join(
                        [row["use"], row["operation"], *row["rows"], row["read"]]
                    )
                )
        dest.write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("run", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    views(args.run, args.out)
