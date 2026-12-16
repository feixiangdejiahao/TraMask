"""Read the same blinded sources as the writer, once, for offline timing."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.contrast_design import consumer_sources
from eviweave.execution import BaseRepoReader
from experiments.behavioral_masking.construct_budget_20261212.index_checks import clean
from experiments.behavioral_masking.construct_projection_20261212.score import CASES
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs


def collect(run, out):
    out.mkdir(parents=True)
    with BaseRepoReader() as reader:
        tasks, _, delivered, bases = load_blind_case_inputs(CASES, repo_reader=reader)

        def material(sid):
            folder = run / "plan/cases" / sid
            items = read_json(folder / "selection.json")
            base = bases[sid]["__base_slot__"]["checkpoint"]
            slot = delivered[sid]["__delivered_slot__"]
            assert slot["checkpoint"] == read_json(folder / "checkpoint.json")
            test = slot["files"][0]["destination"]
            cp = {"base": base, "delivered": slot["checkpoint"]}

            def contents(version, path):
                text = reader.read_blob_at(
                    image_id=cp[version]["image_id"],
                    head=cp[version]["head"],
                    rel_path=path,
                )
                return clean(text, script=False)

            def search(version, pattern):
                return reader.search_at(
                    image_id=cp[version]["image_id"],
                    head=cp[version]["head"],
                    pattern=pattern,
                )

            sources = consumer_sources(tasks[sid], items, test, contents, search)
            paths = reader.paths_at(image_id=base["image_id"], head=base["head"])
            write_json(
                out / f"{sid}.json",
                {"slot": test, "sources": sources, "paths": sorted(paths)},
            )
            print(sid, *map(len, sources), len(paths), flush=True)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(material, CASES))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("run", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    collect(args.run, args.out)
