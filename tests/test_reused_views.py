"""An interleave ablation can share discovery, never design or elapsed clocks."""

import time

import pytest

from eviweave.artifacts import read_json, write_json
from eviweave.contrast_table import VIEWS
from experiments.behavioral_masking.construct_default_20261213 import timing
from experiments.behavioral_masking.construct_default_20261213.schedule import Trial
from experiments.behavioral_masking.construct_transfer_20261212.score import (
    planning_usage,
)


def frozen_trial(tmp_path, rejected):
    source = tmp_path / "original"
    write_json(
        source / "plan/plan.json",
        {
            "method": "contrast",
            "rejected_views": rejected,
            "failures": {"S004": {"stage": "design"}},
        },
    )
    (source / "freeze.txt").touch()
    return Trial(
        time.monotonic(),
        tmp_path / "ablation/plan",
        tmp_path / "history",
        method="interleave",
        reuse_views=source,
    )


def test_reuse_preserves_discovery_and_counts_only_live_calls_in_concurrency(tmp_path):
    rejected = {"S004": {"factors": "incomplete reply"}}
    trial = frozen_trial(tmp_path, rejected)
    old, new = {}, {}
    payload = {"model": timing.MODEL}
    response = dict(
        payload, usage={"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}
    )
    windows = {"plan": [], "gen": [], "docker": []}
    table = [
        {
            "use": str(i),
            "view": "decisions",
            "pair": 0,
            "check": 0,
            "step": 0,
            "operation": "open",
            "rows": ["default", "explicit"],
            "read": "status",
        }
        for i in range(11)
    ]
    for i, sid in enumerate(timing.CASES):
        src = trial.reuse_views / "plan/cases" / sid
        dst = trial.out / "cases" / sid
        cp = {"head": sid}
        write_json(src / "checkpoint.json", cp)
        write_json(src / "evidence.json", {"checks": sid})
        write_json(trial.checks / f"{sid}.json", {"text": sid})
        for stage in (*VIEWS, "design"):
            write_json(src / stage / "request.json", payload)
            write_json(src / stage / "response.json", response)
        offered = table if i == 0 else table[:1]
        write_json(src / "suggestions.json", offered)
        write_json(src / "selection.json", [{"invalid": "design failed"}])
        trial.plan(None, sid, None, None, cp, None, {})
        assert not (dst / "design").exists()
        assert not (dst / "trace").is_symlink()
        assert (dst / "suggestions.json").read_bytes() == (
            src / "suggestions.json"
        ).read_bytes()
        selected = read_json(dst / "selection.json")
        assert [item["basis"][0] for item in selected] == offered[:10]

        # One writer call per selected question, no native attempt.
        case = trial.out.parent / "gen/cases" / sid
        write_json(case / "frozen.json", {"probes": []})
        writer = case / "agentic_construct"
        write_json(writer / "selection.json", selected)
        a, b = 1 + 80 * i, 1 + 6 * i
        for question in selected:
            slot = writer / f"exec/slot_{question['rank']:02d}"
            write_json(
                slot / "discovered_context.json", {"turns": 1, "probe_attempts": []}
            )
            write_json(slot / "agent/turn_01_request.json", payload)
            write_json(slot / "agent/turn_01_response.json", response)
            windows["gen"].append([b + 1, b + 4])
        old[sid] = {
            "start": a,
            "views_ready": a + 20,
            "planned": a + 55,
            "frozen": a + 80,
        }
        new[sid] = {"start": b, "planned": b + 1, "frozen": b + 6}
    assert trial.meta["rejected_views"] == rejected and not trial.meta["failures"]
    usage = planning_usage({"ranked": str(trial.out), "transfer": "real"})
    assert usage["total_tokens"] == len(timing.CASES) * 3 * 3
    write_json(
        trial.reuse_views / "gen/timing.json",
        {"setup": 1, "elapsed": a + 81, "cases": old},
    )
    write_json(
        trial.out.parent / "gen/timing.json",
        {"setup": 1, "elapsed": b + 7, "cases": new, "windows": windows},
    )
    summary, rows = timing.measure(trial.out.parent)
    assert summary["peak"]["plan"] == summary["requests"]["plan"] == 0
    assert summary["requests"]["gen"] == len(windows["gen"])
    assert summary["peak"]["llm"] == 10
    assert summary["reused_plan_requests"] == len(timing.CASES) * 3
    assert summary["wall_s"] == b + 7 and summary["mean_with_shared_s"] == 8
    assert summary["mean_estimated_with_shared_s"] == 30
    assert summary["within_target_with_shared"] is None
    assert all(row["reused_views_s"] == 20 for row in rows)


def test_reuse_requires_same_checkpoint_and_history_and_preserves_failure(tmp_path):
    errors = {stage: "incomplete reply" for stage in VIEWS}
    trial = frozen_trial(tmp_path, {"S004": errors})
    src = trial.reuse_views / "plan/cases/S004"
    cp = {"head": "original"}
    write_json(src / "checkpoint.json", cp)
    write_json(src / "evidence.json", {"checks": "original"})
    write_json(trial.checks / "S004.json", {"text": "changed"})
    with pytest.raises(ValueError, match="delivery"):
        trial.plan(None, "S004", None, None, {"head": "other"}, None, {})
    with pytest.raises(ValueError, match="history"):
        trial.plan(None, "S004", None, None, cp, None, {})
    write_json(trial.checks / "S004.json", {"text": "original"})
    for stage in VIEWS:
        write_json(src / stage / "request.json", {"model": timing.MODEL})
    trial.plan(None, "S004", None, None, cp, None, {})
    assert trial.meta["failures"]["S004"]["reason"] == errors
    assert all(
        "invalid" in item for item in read_json(trial.out / "cases/S004/selection.json")
    )
