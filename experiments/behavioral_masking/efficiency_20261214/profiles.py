"""Check every distinct native fragment in the frozen selection against an earlier build."""

import argparse
import gzip
import importlib
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path
from time import process_time

from eviweave.artifacts import write_json
from eviweave.program_search import program_profile


def compare(before, inputs, out):
    spec = importlib.util.spec_from_file_location(
        "before_efficiency", before / "eviweave/__init__.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    old = importlib.import_module("before_efficiency.program_search").program_profile
    seen = set()
    counts = Counter()
    elapsed = Counter()
    for file in sorted(inputs.glob("S*/packages.json.gz")):
        sid = file.parent.name
        with gzip.open(file) as f:
            packages = json.load(f)
        for pair in packages.values():
            for p in pair:
                if p["kind"] == "interface_projection" or p["id"] in seen:
                    continue
                seen.add(p["id"])
                counts[sid] += 1
                models = [("old", old), ("new", program_profile)]
                if len(seen) % 2:
                    models.reverse()
                profiles = []
                for label, analyze in models:
                    start = process_time()
                    profiles.append(
                        analyze(p, collect_material_facts=p["agent_eligible"])
                    )
                    elapsed[label] += process_time() - start
                assert profiles[0] == profiles[1], (file, p["id"])
        print(sid, counts[sid], len(seen), elapsed, flush=True)
    out.mkdir(parents=True)
    write_json(
        out / "profiles.json", {"cases": counts, "matched": len(seen), "cpu": elapsed}
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    for field in ("before", "inputs", "out"):
        cli.add_argument(field, type=Path)
    compare(**vars(cli.parse_args()))
