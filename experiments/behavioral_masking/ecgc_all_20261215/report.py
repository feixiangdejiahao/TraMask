"""Join judgments only after selection. Keep all receipts and unscored rows visible."""

import argparse
import csv
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from statistics import median

import tomllib

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import (
    ROOT,
    SKIP,
    deliveries,
)
from experiments.behavioral_masking.ecgc_all_20261215.panel import TASKS
from experiments.behavioral_masking.ecgc_all_20261215.review import (
    MODELS,
    RESEARCH,
    rows,
)
from experiments.behavioral_masking.ecgc_distinctions_20261215.transfer import (
    INVENTORY,
    PANEL,
    repository,
)


def table(out, data):
    with out.open("x") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=list(data[0]), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(data)


def measure(folder):
    status = read_json(folder / "status.json")["status"]
    usage = (
        read_json(folder / "usage.json")["usage"]
        if (folder / "usage.json").is_file()
        else None
    )
    choices = (
        read_json(folder / "choices.json")
        if status in {"ranked", "no_host", "self_contained"}
        else []
    )
    live = [r for r in choices if "invalid" not in r]
    invalid = Counter(r["invalid"] for r in choices if "invalid" in r)
    assert len(choices) <= 10
    assert [r["rank"] for r in choices] == list(range(1, len(choices) + 1))
    counts = Counter(r["path"]["origin"] for r in live)
    held = [r for r in live if r["path"]["origin"] != "program"]
    n_draft = (
        sum("invalid" not in r for r in read_json(folder / "draft.json"))
        if status == "ranked"
        else 0
    )
    return {
        "status": status,
        "n": len(choices),
        "valid": len(live),
        "invalid": invalid.total(),
        "duplicates": invalid["duplicate instruction"],
        "bad_endpoints": invalid["unbound or identical endpoints"],
        "draft_valid": n_draft,
        "lost_draft": n_draft - len(held),
        "program": counts["program"],
        "semantic": counts["semantic"],
        "combined": counts["combined"],
        "distinct_pairs": len({(r["host"], r["donor"]) for r in live}),
        "donor_D": sum(r["donor"].startswith("D") for r in held),
        "donor_X": sum(r["donor"].startswith("X") for r in held),
        "aligned": sum(r["path"]["at"]["call"] is not None for r in held),
        "linked": sum(bool(r["path"]["links"]) for r in held),
        "requested": int((folder / "request.json").is_file()),
        "input_tokens": usage["prompt_tokens"] if usage else 0,
        "output_tokens": usage["completion_tokens"] if usage else 0,
        "http_seconds": read_json(folder / "http.json")["seconds"]
        if (folder / "http.json").is_file()
        else 0,
    }, choices


def aggregate(data):
    ran = [r for r in data if r["status"] != "metadata"]
    known = [r for r in ran if r["criterion_status"] == "clear"]
    fail = [r for r in ran if r["outcome"] == "fail"]
    success = [r for r in ran if r["outcome"] == "pass"]
    behavioral = [r for r in known if r["category"] == "behavioral"]

    def scores(group):
        return {
            "n": len(group),
            "any": sum(r["grade"] == "E" for r in group),
            "target": sum(r["basis"] == "target" for r in group),
            "pure_nonempty": sum(r["pure"] > 0 for r in group),
            "pure_slots": sum(r["pure"] for r in group),
            "pure_E": sum(r["pure_grade"] == "E" for r in group),
            "grade": Counter(r["grade"] for r in group),
            "blocker": Counter(r["blocker"] for r in group),
            "no_valid": sum(not r["valid"] for r in group),
            "with_invalid": sum(bool(r["invalid"]) for r in group),
            "with_displacement": sum(r["lost_draft"] > 0 for r in group),
            "lost_draft": sum(r["lost_draft"] for r in group),
        }

    stats = [
        "n",
        "valid",
        "invalid",
        "duplicates",
        "bad_endpoints",
        "draft_valid",
        "lost_draft",
        "program",
        "semantic",
        "combined",
        "donor_D",
        "donor_X",
        "aligned",
        "linked",
        "requested",
        "input_tokens",
        "output_tokens",
        "raw",
        "paths",
        "pure",
    ]
    return {
        "count": len(data),
        "tasks": len({r["task"] for r in data}),
        "original": Counter(r["outcome"] for r in data),
        "in_scope": len(ran),
        "status": Counter(r["status"] for r in data),
        "ten_pairs": sum(r["pairs"] == 10 for r in ran),
        "ten_valid": sum(r["valid"] == 10 for r in ran),
        "with_pure": sum(bool(r["pure"]) for r in ran),
        "with_valid": sum(bool(r["valid"]) for r in ran),
        "pass": len(success),
        "pass_has_valid": sum(bool(r["valid"]) for r in success),
        "pass_has_pure": sum(bool(r["pure"]) for r in success),
        "needs_contract": sum(r["needs_contract"] for r in ran),
        "counts": {k: sum(r[k] for r in ran) for k in stats},
        "median_prepare_s": median(r["prepare_s"] for r in ran),
        "median_http_s": median(r["http_seconds"] for r in ran if r["requested"]),
        "fail": scores(fail),
        "clear": scores(known),
        "behavioral": scores(behavioral),
        "clear_by_category": {
            name: scores([r for r in known if r["category"] == name])
            for name in sorted({r["category"] for r in known})
        },
        "hits_by_source": Counter(r["hit_origin"] for r in fail if r["grade"] == "E"),
        "hits_by_rank": Counter(r["rank"] for r in fail if r["grade"] == "E"),
    }


def main(batches, out):
    official = deliveries()
    truth = rows(Path(f"{ROOT}_outcomes_r03/outcomes.tsv"))
    pure = {r["key"]: r for r in rows(RESEARCH / "pure.tsv")}
    grades = {}
    for short, model in MODELS.items():
        for r in rows(RESEARCH / (short + ".tsv")):
            k = r["key"]
            assert (
                k not in grades
                and official[k]["model"] == model
                and official[k]["trial"] == r["trial"]
            )
            grades[k] = r
    index = {}
    for batch in batches:
        config = read_json(batch / "batch.json")
        assert config["options"] == {
            "model": "ds/deepseek-flash",
            "reasoning_effort": "none",
        }
        for key, src in config["cases"].items():
            assert key not in index
            index[key] = Path(src), batch / key
    assert set(index) == {k for k, c in official.items() if c["task"] not in SKIP}
    assert set(grades) == {
        r["key"] for r in truth if r["outcome"] == "fail" and r["key"] in index
    }
    ids = read_json(PANEL)
    development = [c for c in read_json(INVENTORY)["cases"] if c["case"] in ids]
    seen_tasks = {c["task"] for c in development}
    seen_repos = {repository(c["repository"]) for c in development}
    seen_patches = {
        (c["task"], sha256(Path(c["submitted_patch"]).read_bytes()).hexdigest())
        for c in development
    }
    combined = []
    for r in sorted(truth, key=lambda x: x["key"] not in index):
        k = r["key"]
        base = {
            name: r[name]
            for name in (
                "key",
                "model",
                "task",
                "trial",
                "patch_sha256",
                "outcome",
                "criterion_status",
                "category",
            )
        }
        if k not in index:
            combined.append({**base, "status": "metadata"})
            continue
        task = r["task"]
        meta = tomllib.loads((TASKS / task / "task.toml").read_text())["metadata"]
        repo = repository(meta["repository_url"])
        base.update(
            repository=repo,
            language=meta["language"],
            group="same_task"
            if task in seen_tasks
            else "same_repo_new_task"
            if repo in seen_repos
            else "new_repo",
        )
        assert (task, r["patch_sha256"]) not in seen_patches
        src, folder = index[k]
        stats = read_json(src / "stats.json")
        assert (
            stats["patch_sha256"] == r["patch_sha256"] and stats["trial"] == r["trial"]
        )
        metrics, choices = measure(folder)
        if metrics["requested"]:
            original = read_json(src / "request.json")
            request = read_json(folder / "request.json")
            assert [m["content"] for m in request["messages"]] == [
                original["system"],
                original["prompt"],
            ]
        record = {
            **base,
            **{
                name: stats[name]
                for name in (
                    "pairs",
                    "hosts",
                    "neighbors",
                    "interfaces",
                    "raw",
                    "paths",
                    "pure",
                    "needs_contract",
                    "prepare_s",
                )
            },
            **metrics,
        }
        grade = grades.get(k)
        origin = ""
        if grade:
            assert grade["grade"] in "ERHNUF" and (grade["grade"] == "E") == (
                grade["basis"] in ("target", "other")
            )
            assert bool(stats["pure"]) == (k in pure)
            if grade["grade"] == "E":
                pos = int(grade["rank"])
                assert 1 <= pos <= 10
                origin = choices[pos - 1]["path"]["origin"]
        record.update(
            {
                name: grade[name] if grade else ""
                for name in ("grade", "rank", "basis", "blocker", "reason")
            }
        )
        record.update(
            {
                "hit_origin": origin,
                "pure_grade": pure[k]["grade"] if k in pure else "",
                "panel": str(src),
                "ranking": str(folder),
            }
        )
        combined.append(record)
    by_task = defaultdict(list)
    for row in combined:
        by_task[row["task"]].append(row)
    matched = []
    for task, items in sorted(by_task.items()):
        clear = [r for r in items if r["criterion_status"] == "clear"]
        matched.append(
            {
                "task": task,
                "failed": sum(r["outcome"] == "fail" for r in items),
                "clear": len(clear),
                "hits": sum(r["grade"] == "E" for r in clear),
                **{
                    n: next(
                        (r.get("grade") or r["outcome"])
                        for r in items
                        if r["model"] == model
                    )
                    for n, model in MODELS.items()
                },
            }
        )
    summary = {
        "all": aggregate(combined),
        "models": {
            n: aggregate([r for r in combined if r["model"] == model])
            for n, model in MODELS.items()
        },
        "overlap": {
            group: aggregate([r for r in combined if r.get("group") == group])
            for group in ("same_task", "same_repo_new_task", "new_repo")
        },
        "failures_per_task": Counter(t["failed"] for t in matched),
        "clear_per_task": Counter(t["clear"] for t in matched),
        "hits_per_task": Counter(t["hits"] for t in matched),
    }
    out.mkdir()
    table(out / "deliveries.tsv", combined)
    table(out / "tasks.tsv", matched)
    pilot = Path(f"{ROOT}_hybrid_r02")
    paired = []
    lookup = {r["key"]: r for r in combined}
    for f in sorted(pilot.glob("*/choices.json")):
        key = f.parent.name
        row = lookup[key]
        path = Path(row["ranking"])
        assert (
            read_json(f.parent / "request.json")["messages"]
            == read_json(path / "request.json")["messages"]
        )
        measure_a, _ = measure(f.parent)
        paired.append(
            {
                "key": key,
                "trial": row["trial"],
                "huawei": measure_a["valid"],
                "ds": row["valid"],
                "ds_status": row["status"],
                "huawei_s": measure_a["http_seconds"],
                "ds_s": row["http_seconds"],
            }
        )
    table(out / "paired.tsv", paired)
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("batches", type=Path, nargs="+")
    args = p.parse_args()
    main(args.batches, args.out)
