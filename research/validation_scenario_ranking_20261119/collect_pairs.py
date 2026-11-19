"""Save the complete A+B bodies behind the frozen final-selector inputs."""

import argparse
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory


def read(path):
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as stream:
            return json.load(stream)
    return json.loads(path.read_bytes())


def collect(job):
    archive, case, out = job
    script = archive / "code/scripts/search_material_portfolio.py"
    source = script.read_text()
    line = "    write(work/'choices.json',choices)\n"
    assert source.count(line) == 1
    source = source.replace(line, line + "    write(work/'all_pairs.json.gz',payloads)\n")
    scope = {"__file__": str(script), "__name__": "archived_portfolio"}
    exec(compile(source, str(script), "exec"), scope)  # noqa: S102 (frozen project code)
    original = archive / "cohort/cases" / case
    previous = original / "portfolio/cases" / case
    public = read(original / "restore/public_inputs.json")[case]
    with TemporaryDirectory(prefix="eviweave-pairs-") as temporary:
        staging = Path(temporary)
        (staging / "cases").mkdir()
        (staging / "inputs_connections_n88_r04").symlink_to(original / "restore", target_is_directory=True)
        (staging / "selection_connections_n88_r04").symlink_to(original / "native", target_is_directory=True)
        scope["search"]((staging, case, public, ["ts", "guest"]))
        actual = staging / "cases" / case
        for name in ("rankings.json", "choices.json", "packages.json.gz"):
            assert read(actual / name) == read(previous / name), (case, name)
        candidates = {row["complete_identity"] for rows in read(previous / "rankings.json").values()
                      for row in rows}
        payload = read(actual / "all_pairs.json.gz")
        assert set(payload) == candidates, case
        (out / (case + ".json.gz")).write_bytes((actual / "all_pairs.json.gz").read_bytes())
        print(case, len(candidates), flush=True)
        return len(candidates)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    archive, out = args.archive.resolve(), args.out.resolve()
    cases = args.cases or sorted(p.name for p in (archive / "cohort/cases").iterdir())
    out.mkdir()
    jobs = [(archive, case, out) for case in cases]
    with ProcessPoolExecutor(max_workers=args.workers, max_tasks_per_child=1) as pool:
        count = sum(pool.map(collect, jobs))
    print(f"{len(cases)} traces, {count} exact material pairs")


if __name__ == "__main__":
    main()
