"""Compare frozen rankings, joining manual criteria only after ranking completes."""

import argparse
import csv
import gzip
import json
import statistics
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from time import perf_counter

import tomllib

from eviweave import grounded
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.observation_ranking_20261214.frozen import (
    describe,
    load_grounded_evidence,
    select,
)
from experiments.behavioral_masking.observation_ranking_20261214.replay import CASES
from experiments.behavioral_masking.observation_ranking_20261214.trials import TASKS

ROOT = Path("results/behavioral_masking")
STUDY = Path("research/observation_ranking_20261214")
RUN = ROOT / "20261214_observation_ranking"
NAMES = {
    "deepseek-v4.1-flash-1017": "deepseek",
    "glm-5-3-flash": "glm",
    "gpt-6-luna": "luna",
}


def rows(path):
    with path.open() as f:
        return list(csv.DictReader(f, delimiter="\t"))


def save(path, data):
    with path.open("x") as f:
        writer = csv.DictWriter(
            f, fieldnames=data[0].keys(), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(data)


def replay(path):
    with gzip.open(path) as stream:
        d = json.load(stream)
    original = d["candidates"]
    start = perf_counter()
    proposed = select(d["material"], d["analyses"], d["qualified"], original)
    elapsed = perf_counter() - start
    base = [c for c in original if c["B"] is not None]
    new = [c for c in proposed if c["B"] is not None]
    programs = {p["id"]: p for p in d["material"]}
    assert len(proposed) <= 10 and len(new) >= len(base)
    assert len({r["B"] for r in new}) == len(new)
    assert len({frozenset((r["A"], r["B"])) for r in new}) == len(new)
    trial = d["case"]
    summary = {
        "model": NAMES[trial["model"]],
        "task": trial["task"],
        "trial": trial["trial"],
    }
    changes = []
    for rank, c in enumerate(new, 1):
        a, b = c["A"], c["B"]
        q = d["qualified"][c["pair_index"]]
        assert [d["material"][q[k]]["id"] for k in ("a", "b")] == [a, b]
        assert programs[a]["agent_eligible"]
        if "observation" not in c:
            assert c == base[rank - 1]
            continue
        hint = c["observation"]
        old = base[rank - 1] if rank <= len(base) else None
        change = (
            "add" if old is None else "annotate" if old["id"] == c["id"] else "exchange"
        )
        prompt = describe(rank, {"A": programs[a], "B": programs[b]}, hint)
        changes.append(
            {
                **summary,
                "rank": rank,
                "action": change,
                "kind": hint["kind"],
                "api": hint["api"],
                "A": a,
                "B": b,
                "old_A": old["A"] if old else "",
                "old_B": old["B"] if old else "",
                "prompt": prompt.replace("\n", " | "),
            }
        )
    summary.update(
        qualified=len(d["qualified"]),
        single_sided=len(original) - len(base),
        old_pairs=len(base),
        new_pairs=len(new),
        added=len(new) - len(base),
        exchanged=sum(r["action"] == "exchange" for r in changes),
        annotated=sum(r["action"] == "annotate" for r in changes),
        seconds=round(elapsed, 6),
        ids=" ".join(r["id"] for r in new),
    )
    return summary, changes


def original_suite(out):
    selected, delivery = {}, []
    for case in CASES:
        folder = Path(f"{RUN}_treatment_r01") / case
        if (folder / "scope.json").exists():
            continue
        baseline = read_json(Path(f"{RUN}_control_r01") / case / "choices.json")
        final = read_json(folder / "choices.json")
        assert len(baseline) == len(final) <= 10
        evidence = load_grounded_evidence(folder, "")
        control = load_grounded_evidence(Path(f"{RUN}_control_r01") / case, "")
        assert evidence["changes"] == control["changes"]
        _, prompt = grounded.design_input(
            {"issue": "", "submitted_patch": ""}, evidence
        )
        for row in final:
            rank = row["rank"]
            item = {"rank": rank, "pair_ranks": [rank], "checks": []}
            _, writer, _, _ = grounded.writer_context(item, evidence)
            hint = evidence["relations"].get(str(rank), "")
            fixed = str(rank) in evidence["changes"]
            if not fixed:
                assert hint in prompt and hint in writer
            delivery.append(
                {
                    "case": case,
                    "rank": rank,
                    "fixed": int(fixed),
                    "changed": int(
                        row["complete_identity"]
                        != baseline[rank - 1]["complete_identity"]
                    ),
                    "hint": hint.replace("\n", " | ")
                    if hint.startswith("Static combination")
                    else "",
                }
            )
        selected[case] = (
            [r["complete_identity"] for r in baseline],
            [r["complete_identity"] for r in final],
        )
    save(out / "delivery.tsv", delivery)
    known_pairs = set()
    support = []
    for row in rows(ROOT / "20261214_construct_rank_audit_r01/families.tsv"):
        case = row["case"]
        if case not in selected:
            continue
        before, after = selected[case]
        known = {before[int(i) - 1] for i in row["known_P"].split()}
        known_pairs.update((case, identity) for identity in known)
        support.append(
            {
                "case": case,
                "family": row["family"],
                "known": len(known),
                "retained": len(known & set(after)),
            }
        )
    save(out / "original_support.tsv", support)
    return {
        "cases": len(selected),
        "pairs": sum(len(a) for a, b in selected.values()),
        "replacements": sum(len(set(b) - set(a)) for a, b in selected.values()),
        "gaps": len(support),
        "fixed": sum(r["fixed"] for r in delivery),
        "known": sum(r["known"] > 0 for r in support),
        "retained": sum(r["retained"] > 0 for r in support),
        "distinct_supports": len(known_pairs),
        "retained_supports": sum(
            identity in selected[case][1] for case, identity in known_pairs
        ),
    }


def current_suite(out):
    """Current search runs from recovered programs, without later manifest-only data."""
    picks = {}
    checks = []
    for case in CASES:
        directory = Path(f"{RUN}_semantic_r02") / case
        if (directory / "scope.json").exists():
            continue
        archived = (
            ROOT
            / "20261128_semantic_evidence_selection_r01/final"
            / case
            / "choices.json"
        )
        original, base, current = (
            [r["complete_identity"] for r in read_json(file)]
            for file in (
                archived,
                directory / "control.json",
                directory / "choices.json",
            )
        )
        picks[case] = (original, base, current)
        changes = read_json(directory / "check.json")
        checks.append(
            {
                "case": case,
                "control_matches_archive": int(original == base),
                "shared_with_archive": len(set(original) & set(base)),
                "control_pairs": len(base),
                "current_pairs": len(current),
                "new_ranks": " ".join(map(str, changes["changed"])),
                "hints": " ".join(changes["hints"]),
            }
        )
    save(out / "current.tsv", checks)
    counts = Counter()
    for row in rows(ROOT / "20261213_upstream_alignment_r01/families.tsv"):
        if row["case"] not in picks:
            continue
        original, base, current = picks[row["case"]]
        known = {original[int(n) - 1] for n in row["nov28"].split()}
        counts.update(
            {
                "registered": 1,
                "original": bool(known),
                "control": bool(known.intersection(base)),
                "current": bool(known.intersection(current)),
            }
        )
    return dict(counts)


def assess(records, out):
    index = read_json(ROOT / "20261120_oracle_cohort_n88_r01/inventory.json")["cases"]
    familiar = {r["task"]: r["repository"] for r in index if r["case"] in CASES}
    old, new = {}, {}
    outcomes = {}
    for directory in (
        "deepswe_deepseek_v41_flash_20261206",
        "deepswe_gpt6_luna_20261127",
    ):
        for item in read_json(
            Path("results/external_benchmarks") / directory / "trials.json"
        )["rows"]:
            outcomes[NAMES[item["model"]], item["trial_name"]] = (
                "error" if item["errored"] else "pass" if item["passed"] else "fail"
            )
    for row in rows(STUDY / "glm/criteria.tsv"):
        outcomes["glm", row["trial_name"]] = row["outcome"]
    for name in NAMES.values():
        for dest, version in ((old, "r02"), (new, "new")):
            for r in rows(STUDY / name / f"coverage_{version}.tsv"):
                dest[name, r["trial_name"]] = r
    assert old.keys() == new.keys()
    graded = []
    for d in records:
        name, task, trial = d["model"], d["task"], d["trial"]
        conf = tomllib.loads((TASKS / task / "task.toml").read_text())
        repo = conf["metadata"]["repository_url"]
        group = (
            "same_task"
            if task in familiar
            else "same_repo"
            if repo in familiar.values()
            else "new_repo"
        )
        d.update(repository=repo, group=group, outcome=outcomes[name, trial])
        assert ((name, trial) in old) == (d["outcome"] != "pass")
        if (name, trial) not in old:
            continue
        a, b = old[name, trial], new[name, trial]
        assert a["status"] == b["status"] and a["task_name"] == b["task_name"] == task
        assert (
            int(a["pair_count"]) == d["old_pairs"]
            and int(b["pair_count"]) == d["new_pairs"]
        )
        graded.append(
            {
                "model": name,
                "task": task,
                "trial": trial,
                "group": group,
                "repository": repo,
                "status": a["status"],
                "before": a["coverage"],
                "after": b["coverage"],
                "original": a["ranks"],
                "current": b["ranks"],
            }
        )
    assert len(graded) == len(old)
    save(out / "manual.tsv", graded)
    scores = []
    for model in [*NAMES.values(), "all"]:
        for group in ["all", "same_task", "new_task", "new_repo"]:
            subset = [
                r
                for r in graded
                if model in ("all", r["model"])
                and (
                    group in ("all", r["group"])
                    or (group == "new_task" and r["group"] != "same_task")
                )
            ]
            for confidence in ("clear", "assessable"):
                known = [
                    r
                    for r in subset
                    if r["status"] == "clear"
                    or (confidence == "assessable" and r["status"] == "partial")
                ]

                def covered(item, key):
                    return item[key] in {"single", "multi"}

                scores.append(
                    {
                        "model": model,
                        "group": group,
                        "rubric": confidence,
                        "n": len(known),
                        "tasks": len({r["task"] for r in known}),
                        "repositories": len({r["repository"] for r in known}),
                        "before": sum(covered(r, "before") for r in known),
                        "after": sum(covered(r, "after") for r in known),
                        "gained": sum(
                            not covered(r, "before") and covered(r, "after")
                            for r in known
                        ),
                        "lost": sum(
                            covered(r, "before") and not covered(r, "after")
                            for r in known
                        ),
                        "single_before": sum(r["before"] == "single" for r in known),
                        "single_after": sum(r["after"] == "single" for r in known),
                    }
                )
    save(out / "scores.tsv", scores)
    return scores


def main(out, inputs, workers):
    out.mkdir(exist_ok=False)
    paths = sorted(inputs.glob("*/*.json.gz"))
    with ProcessPoolExecutor(workers) as pool:
        results = list(pool.map(replay, paths))
    records = [r for r, c in results]
    changes = [x for r, c in results for x in c]
    save(out / "changes.tsv", changes)
    scores = assess(records, out)
    available = {(r["model"], r["trial"]) for r in records}
    missing = [
        r
        for r in read_json(Path(f"{RUN}_trials_r01/trials.json"))
        if (NAMES[r["model"]], r["trial"]) not in available
    ]
    save(out / "ranking.tsv", records)
    metrics = {}
    for model in NAMES.values():
        subset = [r for r in records if r["model"] == model]
        metrics[model] = dict(
            n=len(subset),
            **{
                k: sum(r[k] for r in subset)
                for k in ("old_pairs", "new_pairs", "added", "exchanged", "annotated")
            },
            changed=sum(bool(r["added"] or r["exchanged"]) for r in subset),
            old_empty=sum(r["old_pairs"] == 0 for r in subset),
            new_empty=sum(r["new_pairs"] == 0 for r in subset),
        )
    measured = [r["seconds"] for r in records]
    write_json(
        out / "summary.json",
        {
            "original": original_suite(out),
            "current": current_suite(out),
            "missing_static_inputs": missing,
            "rankings": metrics,
            "observations": dict(Counter(r["kind"] for r in changes)),
            "median_seconds": statistics.median(measured),
            "max_seconds": max(measured),
            "p95_seconds": statistics.quantiles(measured, n=20)[18],
            "manual": [r for r in scores if r["model"] == "all"],
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--inputs", type=Path, default=Path(f"{RUN}_static_r02"))
    parser.add_argument("--workers", type=int, default=10)
    args = parser.parse_args()
    main(args.out, args.inputs, args.workers)
