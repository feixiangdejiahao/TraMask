"""Compare costs for fixed, versioned manifest inputs. No inference or grading."""

from pathlib import Path
import cProfile
import pstats
import sys
from time import perf_counter
from statistics import median

from eviweave.artifacts import read_json, write_json
from eviweave.combination_guidance import manifest_panel
from eviweave.observation_frontier import _spread

if __name__ == "__main__":
    panel, out = map(Path, sys.argv[1:])
    out.mkdir()
    root = Path(read_json(panel / "batch.json")["manifests"])
    cp = cProfile.Profile()
    cp.runcall(manifest_panel, Path(read_json(root / "S040/timings.json")["manifest"]))
    cp.dump_stats(out / "profile")
    with (out / "cost.txt").open("w") as f:
        pstats.Stats(cp, stream=f).strip_dirs().sort_stats("cumulative").print_stats(
            52
        ).sort_stats("time").print_stats(38)
    scale = {}
    for n in (500, 1000, 2000):
        cost = []
        for _ in range(3):
            entries = {i: ("x" * 159, {("feature", i)}) for i in range(n)}
            start = perf_counter()
            kept = _spread(entries, 10000)
            cost.append(perf_counter() - start)
        scale[n] = dict(median=median(cost), selected=len(kept))
    write_json(out / "scale.json", scale)
