"""Offline join of benchmark receipts and existing reviews, separate from ranking.

The local panel uses 39 archived GLM trials. --glm-batch replaces those cases
with a single preselected trial per task. The same test failing on another
delivery is a lead for manual review, never an automatic mechanism label.
With --adjudicate, attach manually reviewed targets only after verifying the
actual delivery, original test name and benchmark outcome. A clear benchmark
target may still be ambiguous as a product requirement.
"""

import argparse
import csv
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

ROOT = Path("results/behavioral_masking")
INDEX = ROOT / "20261214_observation_ranking_trials_r01/trials.json"
HISTORY = Path("research/observation_ranking_20261214")
EXTERNAL = Path("results/external_benchmarks")
MODELS = {
    "deepseek-v4.1-flash-1017": "deepseek",
    "glm-5-3-flash": "glm",
    "gpt-6-luna": "luna",
}
DATA = {
    "deepseek": EXTERNAL / "deepswe_deepseek_v41_flash_20261206",
    "luna": EXTERNAL / "deepswe_gpt6_luna_20261127",
}
LIMITED = {"pwntools-tube-multiplexing", "bandit-interprocedural-taint-checks"}
ASSESSMENT = Path("research/ecgc_all_20261215")
ADDRESS = ["model", "task", "trial", "patch_sha256"]
FACTS = ["operation", "trigger", "observation"]
TESTS = ["f2p_total", "f2p_passed", "p2p_total", "p2p_passed"]
DETAIL = [
    "criterion_status",
    "category",
    "failed_test",
    *FACTS,
    "keep",
    "change",
    "read",
    "reason",
    "evidence",
    "basis",
]


def load(path):
    return json.loads(path.read_bytes())


def table(path, rows, fields):
    with path.open("x") as stream:
        writer = csv.DictWriter(stream, fields, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def historical_criteria():
    by_trial = {}
    by_test = defaultdict(list)
    for model, short in MODELS.items():
        source = HISTORY / short / "criteria.tsv"
        with source.open() as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                trial = row["task_name"] if short == "deepseek" else row["trial_name"]
                key = model, trial
                assert key not in by_trial
                by_trial[key] = row
                if row["task_name"] not in LIMITED and row["status"] == "clear":
                    by_test[row["task_name"], row["failed_test"]].append(trial)
    return by_trial, by_test


def panel(glm_batch, official=None, reviews=None):
    cases = load(INDEX)
    if glm_batch:
        glm = load(glm_batch / "verifier.json")
        cases = [r for r in cases if MODELS[r["model"]] != "glm"] + load(
            glm_batch / "trials.json"
        )
        assert len({(r["model"], r["task"]) for r in cases}) == len(cases)
        assert len(cases) == len(MODELS) * len({r["task"] for r in cases})
    else:
        glm = {
            r["trial_name"]: dict(r, ctrf=reviews[r["model"], r["trial_name"]]["ctrf"])
            for r in load(official)["rows"]
            if r["model"] == "glm-5-3-flash"
            and (r["model"], r["trial_name"]) in reviews
        }
    index = {"glm": glm}
    for label, folder in DATA.items():
        index[label] = {
            r["trial_name"]: r for r in load(folder / "trials.json")["rows"]
        }
    assert len({(r["model"], r["trial"]) for r in cases}) == len(cases)
    for c in cases:
        model, task, trial = c["model"], c["task"], c["trial"]
        short = MODELS[model]
        raw = index[short][trial]
        assert (raw["model"], raw["task_name"], raw["trial_name"]) == (
            model,
            task,
            trial,
        )
        status = "error" if raw["errored"] else "pass" if raw["passed"] else "fail"
        assert status == "error" or raw["reward"] == int(status == "pass")
        row = {
            "model": model,
            "task": task,
            "trial": trial,
            "outcome": status,
            "reward": raw["reward"],
            "issue": raw["error_category"] if status == "error" else "",
            "metadata_only": task in LIMITED,
        }
        if task in LIMITED:
            # Retain benchmark outcome solely for denominator accounting.
            yield row, None
            continue
        row["patch_sha256"] = sha256(Path(c["patch"]).read_bytes()).hexdigest()
        if status == "error":
            yield row, None
            continue
        if short == "glm":
            metrics = raw
            report = Path(raw["ctrf"])
        else:
            verifier = DATA[short] / "trial-artifacts" / trial / "verifier"
            report = verifier / "ctrf.json"
            metrics = load(verifier / "reward.json")
            assert metrics["reward"] == raw["reward"]
        row.update({key: metrics[key] for key in TESTS})
        yield row, report


def signed_results(row, report):
    counts = Counter()
    failed = []
    tests = load(report)["results"]["tests"]
    for i, test in enumerate(tests):
        group = test["name"][:5]
        assert group in ("[f2p]", "[p2p]") and test["status"] in ("passed", "failed")
        family = group[1:4]
        counts[f"{family}_total"] += 1
        if test["status"] == "passed":
            counts[f"{family}_passed"] += 1
        else:
            failed.append((i, family, test))
    assert all(counts[k] == row[k] for k in TESTS), row["trial"]
    assert bool(failed) == (row["outcome"] == "fail"), row["trial"]
    row.update(
        ctrf=str(report),
        f2p_failed=row["f2p_total"] - row["f2p_passed"],
        p2p_failed=row["p2p_total"] - row["p2p_passed"],
    )
    return failed


def summarize(rows):
    return {
        "trials": len(rows),
        "tasks": len({r["task"] for r in rows}),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "metadata_only": sum(r["metadata_only"] for r in rows),
        "criteria": dict(Counter(r["criterion_status"] for r in rows)),
        "clear_targets": dict(
            Counter(r["target_group"] for r in rows if r["criterion_status"] == "clear")
        ),
        "named_failures": dict(
            Counter(
                "+".join(k for k in ("f2p", "p2p") if r[k + "_failed"])
                for r in rows
                if r["outcome"] == "fail" and not r["metadata_only"]
            )
        ),
    }


def adjudicate(out, glm_batch):
    reviews = {}
    for name in ["target_scope.tsv", "extra_criteria.tsv"]:
        source = ASSESSMENT / name
        with source.open() as stream:
            for r in csv.DictReader(stream, delimiter="\t"):
                assert r["trial"] not in reviews
                reviews[r["trial"]] = r, str(source)

    rows, targets = [], []
    for row, report in panel(glm_batch):
        trial = row["trial"]
        row["key"] = sha256(trial.encode()).hexdigest()[:16]
        rows.append(row)
        if row["metadata_only"]:
            row["criterion_status"] = "metadata_only"
            continue
        failed = signed_results(row, report) if report else []
        if row["outcome"] == "pass":
            row["criterion_status"] = "pass"
            continue
        review, source = reviews.pop(trial)
        assert row["patch_sha256"] == review["patch_sha256"], trial
        row.update({k: review[k] for k in DETAIL}, criterion_source=source)
        if review["failed_test"]:
            (match,) = [v for v in failed if v[2]["name"] == review["failed_test"]]
            row.update(
                target_group=match[1],
                ctrf_index=match[0],
                ctrf_missing=match[2]
                .get("message", "")
                .startswith("missing from report"),
            )
        if row["criterion_status"] == "clear":
            assert all(row[k] for k in ["failed_test", "keep", "change", "read"]), trial
            if row["ctrf_missing"]:
                assert row["basis"] in {
                    "raw_assertion",
                    "compiler_diagnostic",
                    "timeout+stack",
                }
        targets.append(row)
    assert not reviews and len({r["key"] for r in rows}) == len(rows)

    def totals(items):
        clear = [r for r in items if r["criterion_status"] == "clear"]
        return summarize(items) | {
            "eligible_outcomes": dict(
                Counter(r["outcome"] for r in items if not r["metadata_only"])
            ),
            "clear_categories": dict(Counter(r["category"] for r in clear)),
            "behavioral_targets": dict(
                Counter(
                    r["target_group"] for r in clear if r["category"] == "behavioral"
                )
            ),
            "other_categories": dict(
                Counter(
                    r["category"]
                    for r in items
                    if r["criterion_status"] in {"unresolved", "partial"}
                )
            ),
        }

    columns = [
        *ADDRESS,
        "key",
        "reward",
        "outcome",
        "issue",
        "metadata_only",
        *TESTS,
        "f2p_failed",
        "p2p_failed",
        "target_group",
        *DETAIL,
        "criterion_source",
        "ctrf",
        "ctrf_index",
        "ctrf_missing",
    ]
    summary = {
        "scope": "adjudicated",
        "glm_source": str(glm_batch),
        "all": totals(rows),
        "by_model": {m: totals([r for r in rows if r["model"] == m]) for m in MODELS},
    }
    out.mkdir()
    table(out / "outcomes.tsv", rows, columns)
    table(out / "targets.tsv", targets, columns)
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    )
    print(summary["all"])


def run(out, glm_batch, official):
    reviews, by_test = historical_criteria()
    outcomes, targets, pending, raw_failures = [], [], [], []
    for row, report in panel(glm_batch, official, reviews):
        model, task, trial = row["model"], row["task"], row["trial"]
        prior = reviews.get((model, trial))
        failed = signed_results(row, report) if report else []
        if row["metadata_only"]:
            row["criterion_status"] = "metadata_only"
        elif prior:
            assert task == prior["task_name"] and row["outcome"] != "pass"
            row.update(
                criterion_status=prior["status"],
                criterion_source=str(HISTORY / MODELS[model] / "criteria.tsv"),
            )
            assert prior["patch_sha256"] == row["patch_sha256"]
            if report:
                (match,) = [v for v in failed if v[2]["name"] == prior["failed_test"]]
                row.update(target_group=match[1], failed_test=prior["failed_test"])
                targets.append(
                    {
                        k: row[k]
                        for k in ADDRESS
                        + ["target_group", "criterion_status", "failed_test"]
                    }
                    | {k: prior[k] for k in FACTS}
                )
        else:
            row["criterion_status"] = (
                "pass" if row["outcome"] == "pass" else "unreviewed"
            )
        if row["criterion_status"] not in (
            "metadata_only",
            "clear",
            "pass",
        ):
            pending.append(row)
        if row["criterion_status"] == "unreviewed":
            for i, family, test in failed:
                raw_failures.append(
                    {k: row[k] for k in ADDRESS}
                    | {
                        "ctrf": str(report),
                        "test_index": i,
                        "family": family,
                        "failed_test": test["name"],
                        "message_excerpt": test.get("message", "")[:680],
                        "same_named_history": " ".join(by_test[task, test["name"]]),
                    }
                )
        outcomes.append(row)
    columns = ADDRESS + [
        "reward",
        "outcome",
        "issue",
        "metadata_only",
        *TESTS,
        "f2p_failed",
        "p2p_failed",
        "criterion_status",
        "target_group",
        "failed_test",
        "criterion_source",
        "ctrf",
    ]
    out.mkdir()
    table(out / "outcomes.tsv", outcomes, columns)
    table(
        out / "targets.tsv",
        targets,
        ADDRESS + ["target_group", "criterion_status", "failed_test", *FACTS],
    )
    table(out / "pending.tsv", pending, columns)
    table(
        out / "new_failed_tests.tsv",
        raw_failures,
        ADDRESS
        + [
            "ctrf",
            "test_index",
            "family",
            "failed_test",
            "message_excerpt",
            "same_named_history",
        ],
    )
    summary = {
        "scope": "balanced" if glm_batch else "local",
        "glm_source": str(glm_batch or official),
        "all": summarize(outcomes),
        "by_model": {
            model: summarize([r for r in outcomes if r["model"] == model])
            for model in MODELS
        },
        "unreviewed_failed_tests": len(raw_failures),
        "unreviewed_trials_with_same_named_history": len(
            {r["trial"] for r in raw_failures if r["same_named_history"]}
        ),
    }
    (out / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n"
    )
    print(summary["all"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--glm-batch", type=Path)
    p.add_argument("--adjudicate", action="store_true")
    p.add_argument(
        "--official", type=Path, default=Path("data/deep-swe/deepswe_v1.1_trials.json")
    )
    args = p.parse_args()
    if args.adjudicate:
        if not args.glm_batch:
            p.error("--adjudicate requires --glm-batch")
        adjudicate(args.out, args.glm_batch)
    else:
        run(args.out, args.glm_batch, args.official)
