"""Freeze one GLM-5.3 Flash delivery per DeepSWE v1.1 task before scoring.

Use the earliest recorded trial, regardless of its outcome. Fetch public
artifacts as bytes and never execute model commands. The evaluation records
are separate from the model inputs.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path

import httpx

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS

MODEL = "glm-5-3-flash"
CACHED = Path(
    "results/behavioral_masking/20261214_observation_ranking_trials_r01/trials.json"
)
FIELDS = {
    "trajectory": "agent/trajectory.json",
    "patch": "artifacts/model.patch",
    "ctrf": "verifier/ctrf.json",
    "reward_path": "verifier/reward.json",
}


def cohort(rows):
    first = {}
    for row in sorted(rows, key=lambda r: (r["started_at"], r["trial_name"])):
        if row["model"] == MODEL:
            first.setdefault(row["task_name"], row)
    assert set(first) == {d.name for d in TASKS.iterdir() if d.is_dir()}
    return [first[task] for task in sorted(first)]


def plan(rows, cached, out, base):
    cases, evaluation, jobs = [], {}, []
    for r in rows:
        trial, task = r["trial_name"], r["task_name"]
        locations = {}
        for key, relative in FIELDS.items():
            if task == "pwntools-tube-multiplexing":
                locations[key] = None
                continue
            if trial in cached:
                prior = cached[trial]
                assert (prior["task"], prior["model"]) == (task, MODEL)
                if key in ("trajectory", "patch"):
                    locations[key] = prior[key]
                    continue
                archived = Path(prior["patch"]).parent / relative
                if archived.is_file():
                    locations[key] = str(archived)
                    continue
            path = out / "trial-artifacts" / trial / relative
            locations[key] = str(path)
            jobs.append((trial, key, path, f"{base}/{trial}/{relative}"))
        cases.append(
            {
                "model": MODEL,
                "task": task,
                "trial": trial,
                "trajectory": locations["trajectory"],
                "patch": locations["patch"],
            }
        )
        evaluation[trial] = {
            **r,
            "ctrf": locations["ctrf"],
            "reward_path": locations["reward_path"],
        }
    write_json(out / "trials.json", cases)
    write_json(out / "verifier.json", evaluation)
    return jobs


def fetch(client, trial, key, path, url):
    try:
        response = client.get(url)
    except httpx.TransportError as error:
        return {
            "trial": trial,
            "key": key,
            "error": str(error),
            "type": type(error).__name__,
        }
    if response.status_code != 200:
        return {"trial": trial, "key": key, "error": f"HTTP {response.status_code}"}
    if key != "patch":
        response.json()
    data = response.content
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".download")
    tmp.write_bytes(data)
    tmp.rename(path)
    return {
        "trial": trial,
        "key": key,
        "size": len(data),
        "sha256": sha256(data).hexdigest(),
    }


def run(index, release, out, workers):
    out.mkdir()
    source = read_json(release)
    assert source["release_id"] == "v1.1"
    rows = cohort(read_json(index)["rows"])
    cached = {i["trial"]: i for i in read_json(CACHED) if i["model"] == MODEL}
    jobs = plan(
        rows,
        cached,
        out,
        source["artifact_base_url"] + "/" + source["artifact_key_prefix"],
    )
    print("planned", len(rows), Counter(j[1] for j in jobs), flush=True)
    results = []
    with httpx.Client(timeout=90) as client, ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(fetch, client, *job) for job in jobs]
        for job in as_completed(futures):
            record = job.result()
            results.append(record)
            if "error" in record:
                print(record, flush=True)
            if len(results) % 25 == 0:
                print(len(results), len(jobs), flush=True)
    write_json(out / "downloads.json", results)
    report = {
        "index": str(index),
        "release": source,
        "selection": ["started_at", "trial_name"],
        "tasks": len(rows),
        "metadata_only": sum(
            1 for v in read_json(out / "trials.json") if v["trajectory"] is None
        ),
        "requested": dict(Counter(i[1] for i in jobs)),
        "fetched": dict(Counter(i["key"] for i in results if "sha256" in i)),
        "bytes": sum(i["size"] for i in results if "sha256" in i),
        "errors": [i for i in results if "error" in i],
    }
    write_json(out / "summary.json", report)
    print(report["fetched"], len(report["errors"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument(
        "--index", type=Path, default=Path("data/deep-swe/deepswe_v1.1_trials.json")
    )
    parser.add_argument(
        "--release", type=Path, default=Path("data/deep-swe/deepswe_v1.1_release.json")
    )
    parser.add_argument("--workers", type=int, default=6)
    run(**vars(parser.parse_args()))
