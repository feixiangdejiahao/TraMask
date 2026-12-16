"""Two high-multiplicity source patterns. Report times separately from ECGC."""

import sys
from pathlib import Path
from time import perf_counter

from eviweave.artifacts import write_json
from eviweave.path_selection import _fronts, select
from tests.path_fixtures import call_sites
from tests.test_state_interactions import PY_SOURCE, client


def profile(texts, sources):
    programs = [
        {
            "id": str(i),
            "label": f"U{i}",
            "kind": "direct_script",
            "path": f"/lib/c{i}.py",
            "text": s,
        }
        for i, s in enumerate(texts, 1)
    ]
    work = {"indices": list(range(len(programs))), "neighbors": [], "uses": programs}
    study = {}
    sites = call_sites(programs)
    start = perf_counter()
    chosen = select(
        work,
        programs,
        sites,
        [],
        "",
        sources,
        issues=[],
        observed={},
        study=study,
    )
    return {
        "seconds": perf_counter() - start,
        "raw": study["raw"],
        "pool": len(study["program"]),
        "selected": len(chosen),
    }


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir()
    repeated = [
        "r=process(strict=False,items=[])\nprint(r.data)",
        "r=process(strict=True,items=[2])\nprint(r.data)",
    ]
    report = {
        "repeated": profile(repeated * 120, []),
        "states": profile(
            [client(str(i)) for i in range(90)], [("/lib/port.py", PY_SOURCE.encode())]
        ),
    }
    profiles = [
        frozenset((("first", i), ("second", j)))
        for i in range(90)
        for j in range(90)
        if i != j
    ]
    start = perf_counter()
    levels = _fronts(profiles)
    report["front_seconds"] = perf_counter() - start
    assert len(levels) == 8010 and set(levels.values()) == {0}
    write_json(dest / "summary.json", report)
    print(report)
