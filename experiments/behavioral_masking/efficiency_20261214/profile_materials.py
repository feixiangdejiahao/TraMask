"""Time the production search, counting parses by direct caller without retaining trees."""

import argparse
import resource
import sys
from collections import Counter
from functools import wraps
from pathlib import Path
from time import perf_counter, process_time

import tree_sitter

calls = Counter()
parse_s = Counter()
seen = set()
repeated = Counter()
timings = {}


OriginalParser = tree_sitter.Parser


class MeteredParser:
    def __init__(self, language):
        self.parser = OriginalParser(language)

    def parse(self, source, *args, **kwargs):
        caller = sys._getframe(1).f_globals["__name__"]
        started = perf_counter()
        result = self.parser.parse(source, *args, **kwargs)
        parse_s[caller] += perf_counter() - started
        calls[caller] += 1
        key = hash(self.parser.language), hash(source)
        if key in seen:
            repeated[caller] += 1
        seen.add(key)
        return result


def measure(module, name):
    function = getattr(module, name)

    @wraps(function)
    def timed(*args, **kwargs):
        start = perf_counter(), process_time()
        result = function(*args, **kwargs)
        elapsed = perf_counter() - start[0], process_time() - start[1]
        timings[name] = {"wall_s": elapsed[0], "cpu_s": elapsed[1]}
        print(name, timings[name], flush=True)
        return result

    setattr(module, name, timed)


def profile(manifest, out):
    tree_sitter.Parser = MeteredParser
    from eviweave import material_combinations as mc
    from eviweave import recover_materials as rm
    from eviweave.artifacts import write_json

    out.mkdir(parents=True)
    for name in ("recover_program_catalog", "repository_test_programs"):
        measure(rm, name)
    for name in (
        "recover_materials",
        "search_program_pairs",
        "add_donors",
        "complete",
        "select_combinations",
        "write_combinations",
    ):
        measure(mc, name)
    mc.write_combinations(manifest, out / "selection")
    write_json(
        out / "timings.json",
        {
            "manifest": str(manifest),
            "source": mc.__file__,
            "inclusive": timings,
            "peak_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
            "parses": calls,
            "parse_wall_s": parse_s,
            "repeated_body_parses": repeated,
        },
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("manifest", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    profile(args.manifest, args.out)
