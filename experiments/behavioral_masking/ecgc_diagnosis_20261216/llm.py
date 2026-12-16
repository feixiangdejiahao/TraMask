"""Join released submissions, earlier proposal requests and the two automatic binding rounds."""

import sys
from collections import Counter, defaultdict
from pathlib import Path

from eviweave.artifacts import read_json as load
from eviweave.artifacts import write_json
from experiments.behavioral_masking.construct_format_20261215.report import (
    read_rows,
    save,
)

ROOT = Path("results/behavioral_masking")
PAST = "20261215_ecgc_all_"
NOW = "20261216_ecgc_paths_"


def run(out):
    old = {r["key"]: r for r in read_rows(ROOT / (PAST + "report_r01/deliveries.tsv"))}
    targets = {
        r["key"]: r for r in read_rows(ROOT / (PAST + "outcomes_r03/targets.tsv"))
    }
    current = [
        r
        for r in read_rows(ROOT / (NOW + "coverage_r02/coverage.tsv"))
        if r["split"] == "external"
    ]
    assert len(current) == len({r["key"] for r in current}) == 110
    glm = {
        r["trial"]: r["trajectory"] for r in load(ROOT / (PAST + "glm_r01/trials.json"))
    }
    rows, events, review = [], [], []
    stats = defaultdict(Counter)
    for c in current:
        k = c["key"]
        x = old[k]
        target = targets[k]
        assert (
            x["model"] == target["model"] == c["model"]
            and x["patch_sha256"] == target["patch_sha256"]
        )
        assert x["trial"] == target["trial"]
        model = x["model"]
        trial = x["trial"]
        tf = (
            Path(glm[trial])
            if model == "glm-5-3-flash"
            else Path(target["ctrf"]).parents[1] / "agent/trajectory.json"
        )
        trajectory = load(tf)
        msgs = (
            [m for m in trajectory["messages"] if m["role"] == "assistant"]
            if model == "deepseek-v4.1-flash-1017"
            else [m for m in trajectory["steps"] if m["source"] == "agent"]
        )
        assert msgs
        reasoning = sum(bool(m.get("reasoning_content")) for m in msgs)
        run = ROOT / (NOW + "domain_r06") / k
        latest = load(run / "stats.json")
        old_pass = x["grade"] == "E"
        new_pass = c["confirmed"] != "[]"
        primary = x["basis"] == "target" and old_pass
        row = {
            "key": k,
            "model": model,
            "task": x["task"],
            "trial": trial,
            "patch_sha256": x["patch_sha256"],
            "trajectory": str(tf),
            "actions": len(msgs),
            "saved_reasoning_steps": reasoning,
            "earlier_ranker": x["ranking"],
            "earlier_grade": x["grade"],
            "earlier_basis": x["basis"],
            "earlier_program": x["pure"],
            "earlier_origin": x["hit_origin"],
            "current_raw": latest["candidates"],
            "current_selected": c["valid"],
            "current_asked": latest["question"],
            "current_primary": c["primary"],
            "current_witness": c["confirmed"],
        }
        rows.append(row)
        old_root = Path(x["ranking"])
        for arm, folder in [
            ("earlier", old_root),
            ("pilot", ROOT / (PAST + "hybrid_r02") / k),
            ("initial", ROOT / (NOW + "binding_r01") / k),
            ("final", ROOT / (NOW + "bounds_r01") / k),
        ]:
            if arm == "earlier":
                assert x["requested"] == "1" and (folder / "response.json").is_file()
            elif arm in ("initial", "final"):
                assert latest["question"] == (folder / "response.json").is_file()
            if not (folder / "response.json").is_file():
                continue
            q = load(folder / "request.json")
            cost = load(folder / "usage.json")
            msg = load(folder / "response.json")["choices"][0]["message"]
            assert q["model"] == cost["response_model"]
            events.append(
                {
                    "key": k,
                    "arm": arm,
                    "model": q["model"],
                    "effort": q.get("reasoning_effort", "default"),
                    "has_reasoning": int(bool(msg.get("reasoning_content"))),
                    "status": load(folder / "http.json")["status"],
                    "directory": str(folder),
                }
            )
        for group in [model, "all"]:
            stats[group].update(
                submissions=1,
                submission_has_reasoning=int(bool(reasoning)),
                earlier_E=int(old_pass),
                earlier_primary=int(primary),
                current_E=int(new_pass),
                current_primary=int(c["primary"]),
                retained=int(old_pass and new_pass),
                new=int(not old_pass and new_pass),
                lost=int(old_pass and not new_pass),
                current_asked=int(latest["question"]),
                empty=int(latest["candidates"] == 0),
            )
        if not (old_pass or latest["question"]):
            continue
        prior = load(old_root / "choices.json")[int(x["rank"]) - 1]
        orig = {
            u["label"]: u for u in load(Path(x["panel"]) / "workspace.json")["uses"]
        }
        final = {u["label"]: u for u in load(run / "uses.json")}
        for label in (prior["host"], prior["donor"]):
            assert all(
                orig[label][attr] == final[label][attr]
                for attr in ("path", "kind", "text")
            )
        review.append(
            dict(
                row,
                rank=prior["rank"],
                host=prior["host"],
                donor=prior["donor"],
                both_present=1,
                control=prior["control"],
                variant=prior["variant"],
                read=prior["read"],
                earlier_review=x["reason"],
                current_review=c["note"],
            )
        )
    out.mkdir()
    save(out / "submissions.tsv", rows)
    save(out / "requests.tsv", events)
    save(out / "comparisons.tsv", review)
    counts = Counter(
        (e["arm"], e["model"], e["effort"], e["has_reasoning"]) for e in events
    )
    summary = {
        "submission_breakdown": stats,
        "successful_requests": [
            {"arm": a, "model": m, "reasoning_effort": eff, "has_reasoning": h, "n": n}
            for (a, m, eff, h), n in sorted(counts.items())
        ],
        "tasks": len({x["task"] for x in rows}),
        "union": len(review),
    }
    write_json(out / "summary.json", summary)
    print(summary)


if __name__ == "__main__":
    run(Path(sys.argv[1]))
