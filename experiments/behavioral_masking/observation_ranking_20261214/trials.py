"""Collect static trajectory inputs. Never execute model actions or read test outcomes."""

import argparse
import json
import subprocess
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import tomllib

from eviweave.anchors import SUFFIXES
from eviweave.artifacts import read_json, write_json
from eviweave.invocations import commands
from eviweave.replay.trajectory import MARKER, resolve_submission_actions
from eviweave.shell import inline_sources
from eviweave.slice_behavior import write_behavior_graph

TASKS = Path("data/deep-swe/tasks")
EXTERNAL = Path("results/external_benchmarks")
GLM_DIRS = [
    Path(
        "results/baselines/20261128_full_eval_4baselines_3models_r01/glm53_deepswe_trials"
    ),
    Path("results/cross_model_gap_n30_20261122/trials"),
]
INDEX_READER = Path(__file__).with_name("read_index.py").read_text()


def cases(glm_dirs, glm_index):
    for folder in ("deepswe_gpt6_luna_20261127", "deepswe_deepseek_v41_flash_20261206"):
        root = EXTERNAL / folder
        for row in read_json(root / "trials.json")["rows"]:
            trial = root / "trial-artifacts" / row["trial_name"]
            yield entry(
                row, trial / "agent/trajectory.json", trial / "artifacts/model.patch"
            )
    paths = {
        trial.name: trial
        for root in glm_dirs
        for trial in root.iterdir()
        if trial.is_dir()
    }
    for row in read_json(glm_index)["rows"]:
        if row["model"] == "glm-5-3-flash" and row["trial_name"] in paths:
            trial = paths[row["trial_name"]]
            yield entry(row, trial / "trajectory.json", trial / "model.patch")


def entry(row, trajectory, patch):
    return {
        "model": row["model"],
        "task": row["task_name"],
        "trial": row["trial_name"],
        "trajectory": str(trajectory),
        "patch": str(patch),
    }


def actions_for(case):
    doc = read_json(case["trajectory"])
    if case["model"] == "deepseek-v4.1-flash-1017":
        rows = doc["messages"]
        observed = {row["tool_call_id"] for row in rows if row["role"] == "tool"}
        actions = []
        for step, row in enumerate(rows, 1):
            if row["role"] != "assistant":
                continue
            for index, call in enumerate(row["tool_calls"]):
                assert call["function"]["name"] == "bash"
                command = json.loads(call["function"]["arguments"])["command"]
                if call["id"] not in observed:
                    assert (
                        step == len(rows) - 1
                        and rows[-1]["role"] == "exit"
                        and MARKER in command
                    )
                    continue
                actions.append({"id": f"s{step}_c{index}", "command": command})
        return actions
    if case["model"] == "gpt-6-luna":
        # The ATIF exporter writes the terminal request without an observation.
        terminal = doc["steps"].pop()
        (call,) = terminal["tool_calls"]
        assert (
            not terminal.get("observation") and MARKER in call["arguments"]["command"]
        )
    actions, _boundary = resolve_submission_actions(doc)
    return [{k: row[k] for k in ("id", "command")} for row in actions]


def collect(case, out):
    task = TASKS / case["task"]
    config = tomllib.loads((task / "task.toml").read_text())
    actions = actions_for(case)
    lexical = commands(actions)
    named = sorted(
        {
            path.removeprefix("/app/").split("::")[0]
            for path in lexical["extra_paths"]
            if path.startswith("/app/")
        }
    )
    request = {
        "base": config["metadata"]["base_commit_hash"],
        "patch": Path(case["patch"]).read_bytes().decode(),
        "named": named,
        "extensions": sorted(SUFFIXES),
    }
    image = config["environment"]["docker_image"]
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull=never",
            "-i",
            "--entrypoint",
            "python3",
            "-w",
            "/app",
            image,
            "-I",
            "-c",
            INDEX_READER,
        ],
        input=json.dumps(request).encode(),
        stdout=subprocess.PIPE,
        check=True,
        timeout=180,
    )
    state = json.loads(result.stdout)
    scripts, issues = [], lexical["issues"]
    for row in actions:
        entries = inline_sources(row["command"])
        scripts.extend({**s, "action_id": row["id"]} for s in entries["sources"])
        issues.extend({**i, "action_id": row["id"]} for i in entries["issues"])
    output = {
        "case": case,
        "image": image,
        "state": state,
        "actions": actions,
        "scripts": scripts,
        "writes": lexical["source_literals"],
        "mutations": lexical["source_mutations"],
        "issues": issues,
    }
    write_behavior_graph(out / case["model"] / (case["trial"] + ".json.gz"), output)
    return (
        case["model"],
        case["trial"],
        len(actions),
        len(scripts),
        len(lexical["source_literals"]),
        state["patch_error"] if "patch_error" in state else len(state["files"]),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--glm-dirs", nargs="+", type=Path, default=GLM_DIRS)
    parser.add_argument(
        "--glm-index", type=Path, default=Path("data/deep-swe/deepswe_v1.1_trials.json")
    )
    parser.add_argument("--tasks", nargs="+")
    parser.add_argument("--models", nargs="+")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=False)
    rows = [
        r
        for r in (
            read_json(args.manifest)
            if args.manifest
            else cases(args.glm_dirs, args.glm_index)
        )
        if (not args.tasks or r["task"] in args.tasks)
        and (not args.models or r["model"] in args.models)
    ]
    write_json(args.out / "trials.json", rows)
    with ProcessPoolExecutor(max_workers=args.workers) as workers:
        jobs = [workers.submit(collect, r, args.out) for r in rows]
        for job in as_completed(jobs):
            print(*job.result(), flush=True)
