"""Sample the CPU stack of the single-process production search on Linux."""

import argparse
import signal
from collections import Counter
from pathlib import Path

from profile_materials import profile

from eviweave.artifacts import write_json


def sample(manifest, out):
    stacks = Counter()

    def capture(signum, frame):
        functions = []
        while frame:
            code = frame.f_code
            if "/eviweave/" in code.co_filename:
                name = code.co_filename.rsplit("/", 1)[-1]
                functions.append(f"{name} {code.co_name}:{frame.f_lineno}")
            frame = frame.f_back
        stacks[" <- ".join(functions)] += 1

    signal.signal(signal.SIGPROF, capture)
    signal.setitimer(signal.ITIMER_PROF, 0.02, 0.02)
    try:
        profile(manifest, out)
    finally:
        signal.setitimer(signal.ITIMER_PROF, 0)
    write_json(out / "samples.json", stacks)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("manifest", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    sample(args.manifest, args.out)
