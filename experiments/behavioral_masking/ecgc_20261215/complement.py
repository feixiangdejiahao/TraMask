"""Complete the fixed first half with a new search over uncovered interactions."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.blobs import BlobStore
from experiments.behavioral_masking.combination_pool_20261215.project import read
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.consumer_context import (
    BOUNDARY,
    consumers,
)
from experiments.behavioral_masking.ecgc_20261215.interaction_basis import (
    COMPLEMENT,
    completion_material,
    context,
    extend,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import boundary_material


def prepare(job):
    d, draft, ideas, manifests, pool, target = job
    materials = read(pool / "pool.pkl.gz")
    work = read_json(d / "workspace.json")
    extra = context(work, materials["sites"], materials["issue"])
    fixed = read_json(draft / d.name / "choices.json")
    prompt = read_json(d / "request.json")["prompt"]
    if manifests:
        source = Path(read_json(manifests / d.name / "timings.json")["manifest"])
        store = BlobStore(source.parent / "blobs")
        windows = consumers(work, materials["material"], materials["issue"], store)
        body = boundary_material(extra, windows, fixed)
        system = BOUNDARY
    else:
        proposals = read_json(ideas / d.name / "choices.json")
        for row in proposals:
            if "invalid" not in row:
                assert work["indices"][int(row["host"][1:]) - 1] == row["a"]
        body = completion_material(extra, fixed, proposals)
        system = COMPLEMENT
    dest = target / d.name
    dest.mkdir()
    for name in ("workspace.json", "uses.json"):
        (dest / name).hardlink_to(d / name)
    write_json(
        dest / "request.json",
        {"system": system, "prompt": prompt + "\n\n" + redact(body)},
    )
    return d.name, len(extra), len(prompt + body)


def generate(panel, draft, out, ideas=None, manifests=None):
    out.mkdir()
    sources = read_json(panel / "sources.json")
    write_json(out / "sources.json", sources)
    write_json(
        out / "batch.json",
        {
            "panel": str(panel),
            "fixed": str(draft),
            "ideas": str(ideas),
            "manifests": str(manifests),
        },
    )
    with ProcessPoolExecutor(3) as pool:
        for row in pool.map(
            prepare,
            [
                (panel / s, draft, ideas, manifests, Path(path), out)
                for s, path in sources.items()
            ],
        ):
            print(*row)


def merge(panel, new, out):
    out.mkdir()
    first = Path(read_json(panel / "batch.json")["fixed"])
    write_json(
        out / "batch.json",
        {"fixed": str(first), "completion": str(new), "panel": str(panel)},
    )
    for s in read_json(panel / "sources.json"):
        rows = extend(
            read_json(first / s / "choices.json"), read_json(new / s / "choices.json")
        )
        write_json(out / s / "choices.json", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="operation", required=True)
    for fn, names in (
        (generate, ["panel", "draft", "out"]),
        (merge, ["panel", "new", "out"]),
    ):
        cmd = commands.add_parser(fn.__name__)
        for arg in names:
            cmd.add_argument(arg, type=Path)
        if fn == generate:
            group = cmd.add_mutually_exclusive_group(required=True)
            group.add_argument("--ideas", type=Path)
            group.add_argument("--manifests", type=Path)
    args = vars(parser.parse_args())
    op = args.pop("operation")
    if op == "generate":
        generate(**args)
    else:
        merge(**args)
