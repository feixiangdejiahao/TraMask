"""Unit tests for NL2Repo-Bench integration in eval_harness."""

from __future__ import annotations

import json
from pathlib import Path

from eval_harness.docker_env import DockerContainer
from eval_harness.manifest import build_manifest_from_nl2repobench
from eval_harness.schema import TaskInstance


def test_task_instance_backward_compat_defaults() -> None:
    row = {
        "id": "deepswe__gpt-6-luna__demo",
        "benchmark": "deepswe",
        "model": "gpt-6-luna",
        "slug": "demo",
        "language": "python",
        "trial_name": "demo-trial",
        "image": "demo:latest",
        "task_dir": "/tmp/task",
        "instruction_path": "/tmp/task/instruction.md",
        "patch_path": "/tmp/model.patch",
        "trajectory_path": "/tmp/trajectory.json",
    }
    inst = TaskInstance.from_dict(row)
    assert inst.workdir == "/app"
    assert inst.workspace_tar_path is None
    assert inst.test_commands == ()
    assert inst.test_files == ()
    assert inst.expected_cases == 0


def test_build_manifest_from_nl2repobench(tmp_path: Path) -> None:
    tasks_dir = tmp_path / "test_files"
    tdir = tasks_dir / "more-Itertools"
    tdir.mkdir(parents=True)
    (tdir / "start.md").write_text("# Spec\n", encoding="utf-8")
    (tdir / "test_commands.json").write_text(json.dumps(["pip install -e .", "pytest tests"]), encoding="utf-8")
    (tdir / "test_files.json").write_text(json.dumps(["tests"]), encoding="utf-8")
    (tdir / "test_case_count.txt").write_text("42\n", encoding="utf-8")

    runs_dir = tmp_path / "runs"
    rdir = runs_dir / "more-Itertools"
    rdir.mkdir(parents=True)
    (rdir / "workspace.tar").write_bytes(b"tarbytes")
    (rdir / "trajectory.json").write_text("{}", encoding="utf-8")

    instances = build_manifest_from_nl2repobench(
        model="deepseek-v4-flash",
        tasks_dir=tasks_dir,
        runs_dir=runs_dir,
    )
    assert len(instances) == 1
    inst = instances[0]
    assert inst.benchmark == "nl2repobench"
    assert inst.image == "ghcr.io/multimodal-art-projection/nl2repobench/more-itertools:1.0"
    assert inst.workdir == "/workspace"
    assert inst.workspace_tar_path == rdir / "workspace.tar"
    assert inst.expected_cases == 42
    assert inst.test_commands == ("pip install -e .", "pytest tests")
    assert inst.test_files == ("tests",)

    roundtrip = TaskInstance.from_dict(inst.to_dict())
    assert roundtrip == inst


def test_docker_container_workdir_default_and_override() -> None:
    assert DockerContainer("img:1").workdir == "/app"
    assert DockerContainer("img:1", workdir="/workspace").workdir == "/workspace"


def test_parse_pytest_counts_quiet_and_banner() -> None:
    from eval_harness.docker_env import parse_pytest_counts

    q1 = parse_pytest_counts("............................................................. [100%]\n61 passed in 0.04s\nrc=0\n")
    assert q1["passed"] == 61 and q1["failed"] == 0 and q1["errors"] == 0

    q2 = parse_pytest_counts("599 failed, 365 passed, 2 skipped, 1 warning in 5.20s\n")
    assert q2["passed"] == 365 and q2["failed"] == 599 and q2["skipped"] == 2


def test_scheduler_decouples_local_workers_from_api_semaphore(tmp_path: Path) -> None:
    import threading
    import time
    from eval_harness.docker_env import PreparedImageCache
    from eval_harness.scheduler import ChannelScheduler
    from eval_harness.schema import ChannelSpec, MethodResult, ModelSpec, TokenUsage

    ch = ChannelSpec(
        name="xmcp",
        max_concurrency=2,
        api_key="k",
        base_url=None,
        proxy=None,
        timeout_s=60,
        max_retries=2,
        semaphore=threading.Semaphore(2),
    )
    ms = ModelSpec(
        name="m1",
        channel="xmcp",
        api_type="chat",
        model_id="m1",
        supports_function_calling=True,
        input_usd_per_1m=0.0,
        cached_input_usd_per_1m=0.0,
        output_usd_per_1m=0.0,
    )
    sched = ChannelScheduler({"xmcp": ch}, {"m1": ms}, tmp_path / "out", resume=False, local_workers=6)

    active_local = 0
    max_local = 0
    active_api = 0
    max_api = 0
    lock = threading.Lock()

    instances = [
        TaskInstance(
            id=f"nl2repobench__m1__t{i}",
            benchmark="nl2repobench",
            model="m1",
            slug=f"t{i}",
            language="python",
            trial_name=f"t{i}",
            image="img:1",
            task_dir=tmp_path,
            instruction_path=tmp_path / "start.md",
            patch_path=tmp_path / "ws.tar",
            trajectory_path=tmp_path / "traj.json",
        )
        for i in range(6)
    ]

    def _job(inst: TaskInstance, method: str, art_dir: Path) -> MethodResult:
        nonlocal active_local, max_local, active_api, max_api
        with lock:
            active_local += 1
            max_local = max(max_local, active_local)
        time.sleep(0.05)
        with ch.semaphore:
            with lock:
                active_api += 1
                max_api = max(max_api, active_api)
            time.sleep(0.04)
            with lock:
                active_api -= 1
        with lock:
            active_local -= 1
        return MethodResult(
            id=inst.id,
            benchmark=inst.benchmark,
            model=inst.model,
            slug=inst.slug,
            language=inst.language,
            method=method,
            status="ok",
            duration_s=0.1,
            token_usage=TokenUsage(),
            cost_usd=0.0,
        )

    rows = sched.run_all([(inst, "eviweave") for inst in instances], _job)
    assert len(rows) == 6
    assert max_local >= 4  # local pool ran > api max_concurrency(2)
    assert max_api <= 2    # API semaphore strictly enforced <= 2

    cache = PreparedImageCache()
    assert cache._cache_key(instances[0]) == cache._cache_key(instances[0])
    assert cache._cache_key(instances[0], restore_official_tests=True) != cache._cache_key(instances[0])


def test_endpoint_pool_dynamic_spillover_and_failover() -> None:
    import threading
    import time
    import httpx
    from eval_harness.llm_client import EndpointPool, InsufficientBalanceError
    from eval_harness.schema import ChannelSpec, EndpointSpec

    ch1 = ChannelSpec("ep1_ch", 1, "k1", "https://a/v1", None, 30, 3, threading.Semaphore(1))
    ch2 = ChannelSpec("ep2_ch", 1, "k2", "https://b/v1", None, 30, 3, threading.Semaphore(1))
    ep1 = EndpointSpec("ep1", ch1, "m-a", "chat", priority=0, max_concurrency=1, semaphore=ch1.semaphore)
    ep2 = EndpointSpec("ep2", ch2, "m-b", "chat", priority=1, max_concurrency=1, semaphore=ch2.semaphore)
    eps = (ep1, ep2)

    # 1. Dynamic concurrency spillover: while ep1 is busy, 2nd call spills over to ep2 immediately
    pool = EndpointPool()
    used_eps: list[str] = []
    barrier = threading.Barrier(2, timeout=5)
    lock = threading.Lock()

    def _worker() -> str:
        def _call(ep: EndpointSpec) -> str:
            with lock:
                used_eps.append(ep.name)
            barrier.wait()
            return ep.name
        return pool.execute(eps, _call, max_attempts=3, model_name="test-m")

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert sorted(used_eps) == ["ep1", "ep2"]

    # 2. Seamless failover on transient network error
    pool2 = EndpointPool()
    seen: list[str] = []

    def _fail_ep1(ep: EndpointSpec) -> str:
        seen.append(ep.name)
        if ep.name == "ep1":
            raise httpx.ConnectError("transient network drop")
        return f"ok:{ep.name}"

    assert pool2.execute(eps, _fail_ep1, max_attempts=3, model_name="test-m") == "ok:ep2"
    assert seen == ["ep1", "ep2"]

    # 3. Per-endpoint balance exhaustion isolation -> fails over to ep2; all exhausted -> raises
    pool3 = EndpointPool()

    def _ep1_no_balance(ep: EndpointSpec) -> str:
        if ep.name == "ep1":
            raise RuntimeError("余额不足或无可用资源包")
        return f"ok:{ep.name}"

    assert pool3.execute(eps, _ep1_no_balance, max_attempts=3, model_name="test-m") == "ok:ep2"

    def _all_no_balance(ep: EndpointSpec) -> str:
        raise RuntimeError("insufficient_quota")

    try:
        pool3.execute(eps, _all_no_balance, max_attempts=3, model_name="test-m")
        assert False, "Expected InsufficientBalanceError"
    except InsufficientBalanceError:
        pass


def test_build_manifest_nl2repo_only_failed_and_tar_summary(tmp_path: Path) -> None:
    import tarfile
    from eval_harness.docker_env import read_instance_patch_or_summary

    tasks_dir = tmp_path / "test_files"
    runs_dir = tmp_path / "runs"
    for slug, resolved in [("pass_pkg", True), ("fail_pkg", False)]:
        tdir = tasks_dir / slug
        tdir.mkdir(parents=True)
        (tdir / "start.md").write_text("# Spec\n", encoding="utf-8")
        (tdir / "test_commands.json").write_text(json.dumps(["pytest tests"]), encoding="utf-8")
        (tdir / "test_files.json").write_text(json.dumps(["tests"]), encoding="utf-8")
        (tdir / "test_case_count.txt").write_text("5\n", encoding="utf-8")

        rdir = runs_dir / slug
        rdir.mkdir(parents=True)
        src_py = tmp_path / f"{slug}.py"
        src_py.write_text("def hello():\n    return 1\n", encoding="utf-8")
        with tarfile.open(rdir / "workspace.tar", "w") as tf:
            tf.add(src_py, arcname=f"{slug}/core.py")
        (rdir / "trajectory.json").write_text("{}", encoding="utf-8")
        (rdir / "eval_result.json").write_text(json.dumps({"resolved": resolved}), encoding="utf-8")

    only_fail = build_manifest_from_nl2repobench(model="m", tasks_dir=tasks_dir, runs_dir=runs_dir, only_failed=True)
    assert [x.slug for x in only_fail] == ["fail_pkg"]

    all_rows = build_manifest_from_nl2repobench(model="m", tasks_dir=tasks_dir, runs_dir=runs_dir, only_failed=False)
    assert [x.slug for x in all_rows] == ["fail_pkg", "pass_pkg"]

    summary = read_instance_patch_or_summary(only_fail[0])
    assert "diff --git a/fail_pkg/core.py b/fail_pkg/core.py" in summary
    assert "+def hello():" in summary


def test_models_yaml_loads_multi_endpoint_pool(tmp_path: Path) -> None:
    from eval_harness.manifest import load_models_config

    dotenv = tmp_path / ".env"
    dotenv.write_text("xmcp_api_key=fixture\nxmcp_base_url=https://example.invalid\ndeepseek_api_key=fixture\n")
    channels, models = load_models_config(
        Path(__file__).resolve().parents[1] / "eval_harness/configs/models.yaml",
        dotenv,
    )
    assert "deepseek-v4.1-flash" in models
    ep_names = [ep.name for ep in models["deepseek-v4.1-flash"].endpoints]
    assert ep_names == ["xmcp_huawei", "xmcp_ds", "deepseek_official"]
    assert "glm-5.3-flash" in models
    assert models["glm-5.3-flash"].endpoints[0].model_id == "bigmodel/glm-5.3-flash"


def test_dynamic_env_platform_and_pool_override(tmp_path: Path) -> None:
    from eval_harness.manifest import load_models_config

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "\n".join([
            "xmcp_api_key=k_xmcp",
            "xmcp_base_url=https://llm.xmcp.ltd/",
            "LLM_PLATFORM_BACKUPHUB_API_KEY=k_backup",
            "LLM_PLATFORM_BACKUPHUB_BASE_URL=https://backup.example.com",
            "LLM_PLATFORM_BACKUPHUB_CONCURRENCY=7",
            "LLM_POOL_DEEPSEEK_V4_1_FLASH=xmcp_deepseek_huawei:huawei/deepseek-v4.1-flash-1017@4,backuphub:deepseek-v41@7",
        ]) + "\n",
        encoding="utf-8",
    )
    channels, models = load_models_config(
        Path(__file__).resolve().parents[1] / "eval_harness/configs/models.yaml",
        dotenv,
    )
    assert "backuphub" in channels
    assert channels["backuphub"].base_url == "https://backup.example.com/v1"
    assert channels["backuphub"].max_concurrency == 7
    eps = models["deepseek-v4.1-flash"].endpoints
    assert [(e.channel.name, e.model_id, e.max_concurrency, e.priority) for e in eps] == [
        ("xmcp_deepseek_huawei", "huawei/deepseek-v4.1-flash-1017", 4, 0),
        ("backuphub", "deepseek-v41", 7, 1),
    ]


def test_baseline_faithfulness_fixes(tmp_path: Path) -> None:
    from eval_harness.pytest_evidence import PytestRun, compute_fail_to_pass
    from eval_harness.methods.baselines import (
        is_valid_testora_gold_divergence,
        load_atif_pre_submission_messages,
    )

    # 1. Unrelated gold error must not erase an explicitly passing target test
    target = "test_x.py::test_target"
    gold = compute_fail_to_pass(
        PytestRun(1, {target: "failed"}),
        PytestRun(1, {target: "passed", "test_x.py::test_other": "setup_error"}),
    )
    assert gold.fail_to_pass_items == [target]
    assert not gold.ungraded_items

    # 2. Warning-only difference must not inflate Testora gold divergence
    div, _ = is_valid_testora_gold_divergence(
        0, "result=42\n",
        0, "/app/foo.py:10: DeprecationWarning: old api\nresult=42\n",
    )
    assert div is False

    # 3. Native mini-swe-agent messages format (NL2Repo-Bench) loads cleanly & strips terminal submit
    traj = tmp_path / "trajectory.json"
    traj.write_text(
        json.dumps({
            "messages": [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "build repo"},
                {"role": "assistant", "content": "working", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{\"command\":\"ls\"}"}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "ok"},
                {"role": "assistant", "content": "done", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": "{\"command\":\"echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\"}"}}]},
            ]
        }),
        encoding="utf-8",
    )
    msgs, total_turns, kept_turns = load_atif_pre_submission_messages(traj)
    assert total_turns == 1 and kept_turns == 1
    assert any(m.get("role") == "assistant" and m.get("content") == "working" for m in msgs)
    assert not any("COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in json.dumps(m) for m in msgs)


def test_coverup_multi_python_site_packages_resolution(tmp_path: Path) -> None:
    from eval_harness.methods.baselines import resolve_coverup_site_packages

    for minor in (10, 11, 12, 13):
        venv = ".venv" if minor == 12 else f".venv-3.{minor}"
        (tmp_path / venv / "lib" / f"python3.{minor}" / "site-packages").mkdir(parents=True)
    cfg = {"supported_python_minors": [[3, 10], [3, 11], [3, 12], [3, 13]]}
    assert resolve_coverup_site_packages((3, 10), cfg, tmp_path) == "/opt/coverup/.venv-3.10/lib/python3.10/site-packages"
    assert resolve_coverup_site_packages((3, 11), cfg, tmp_path) == "/opt/coverup/.venv-3.11/lib/python3.11/site-packages"
    assert resolve_coverup_site_packages((3, 12), cfg, tmp_path) == "/opt/coverup/.venv/lib/python3.12/site-packages"
    assert resolve_coverup_site_packages((3, 13), cfg, tmp_path) == "/opt/coverup/.venv-3.13/lib/python3.13/site-packages"
    assert resolve_coverup_site_packages((3, 9), cfg, tmp_path) is None
    assert resolve_coverup_site_packages((3, 7), cfg, tmp_path) is None


def test_is_retryable_api_exception_handles_streaming_api_error() -> None:
    import httpx
    import openai
    from eval_harness.llm_client import is_retryable_api_exception

    req = httpx.Request("POST", "https://api.openai.com/v1/responses")
    assert is_retryable_api_exception(openai.APIError("transient stream failure", request=req, body=None)) is True
    resp_400 = httpx.Response(400, request=req)
    assert is_retryable_api_exception(openai.BadRequestError("bad req", response=resp_400, body=None)) is False
