"""Exercise the real planner and writer paths with synthetic provider responses."""

import json
import time

import httpx
import pytest

from eviweave import llm
from experiments.behavioral_masking.construct_default_20261213.schedule import Trial
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate


def test_xmcp_requires_both_settings(tmp_path, monkeypatch):
    config = {"deepseek_base_url": "https://other.invalid", "deepseek_api_key": "test"}
    monkeypatch.setattr(llm, "_load_env_config", lambda root: config)
    with pytest.raises(ValueError, match="XMCP requires"):
        Trial(
            time.monotonic(),
            tmp_path / "plan",
            None,
            method="grounded_reuse",
            model=llm.XMCP_FLASH,
        )
    assert not (tmp_path / "plan").exists()


@pytest.mark.parametrize("status", [402, 429])
def test_xmcp_trial_stops_before_issuing_writer_after_planner_budget_error(
    tmp_path, monkeypatch, status
):
    config = {"xmcp_base_url": "https://xmcp.invalid", "xmcp_api_key": "test"}
    monkeypatch.setattr(llm, "_load_env_config", lambda root: config)
    monkeypatch.setenv("EVIWEAVE_XMCP_MAX_INFLIGHT", "12")
    monkeypatch.delenv("EVIWEAVE_XMCP_INITIAL_INFLIGHT", raising=False)
    trial = Trial(
        time.monotonic(),
        tmp_path / "plan",
        None,
        method="grounded_reuse",
        model=llm.XMCP_FLASH,
    )
    assert trial.limits["llm"] == 12 and trial.llm.limit == 4
    requests = []

    def respond(request):
        requests.append(request.url.host)
        return httpx.Response(status, json={"error": {"type": "budget_exceeded"}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(llm, "_HTTP_CLIENT", client)
        _, error = trial.ask(tmp_path, "design", ("system", "test"))
        assert "HTTPStatusError" in error
        with pytest.raises(httpx.HTTPError, match="request not sent"):
            trial.chat([], [], tmp_path / "writer", "turn_01")

    assert requests == ["xmcp.invalid"]
    assert len(trial.windows["plan"]) == 1 and not trial.windows["gen"]
    assert (tmp_path / "design/http.json").exists()
    assert not (tmp_path / "writer/turn_01_request.json").exists()
    assert llm.request_window.get() is None


@pytest.mark.parametrize(("headers", "pause"), [({}, 60), ({"Retry-After": "9"}, 9)])
def test_throttled_starts_pause_then_recover_without_retry(monkeypatch, headers, pause):
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds

    gate = XmcpGate(16, lambda: now, initial=8, interval=2.1)
    monkeypatch.setattr(gate.condition, "wait", advance)
    starts = []
    for i in range(20):
        with gate.request(lambda: None):
            starts.append(now)
            assert gate.limit == 8
    assert starts == pytest.approx([i * 2.1 for i in range(20)]) and gate.limit == 16
    with pytest.raises(httpx.HTTPStatusError), gate.request(lambda: None):
        httpx.Response(
            429,
            headers=headers,
            text="too many requests",
            request=httpx.Request("POST", "https://xmcp.invalid"),
        ).raise_for_status()
    failed = now
    for i in range(20):
        with gate.request(lambda: None):
            assert now == pytest.approx(failed + pause + i * 4.2)
            assert gate.limit == 8
    assert gate.interval == 2.1 and gate.limit == 16


def test_xmcp_delayed_record_does_not_compress_post_spacing(tmp_path, monkeypatch):
    config = {"xmcp_base_url": "https://xmcp.invalid", "xmcp_api_key": "test"}
    monkeypatch.setattr(llm, "_load_env_config", lambda root: config)
    monkeypatch.setenv("EVIWEAVE_XMCP_MAX_INFLIGHT", "16")
    monkeypatch.setenv("EVIWEAVE_XMCP_INITIAL_INFLIGHT", "8")
    monkeypatch.setenv("EVIWEAVE_XMCP_INTERVAL", "2.1")
    trial = Trial(
        time.monotonic(),
        tmp_path / "plan",
        None,
        method="grounded_reuse",
        model=llm.XMCP_FLASH,
    )
    assert trial.llm.limit == 8 and trial.llm.maximum == 16
    now = 0.0
    starts = []
    real_write = llm.write_json

    def advance(seconds):
        nonlocal now
        now += seconds

    def delayed_write(path, value):
        if path.name == "request.json":
            advance(3)
        real_write(path, value)

    def respond(request):
        starts.append(now)
        assert request.extensions["timeout"]["connect"] == 15
        assert request.extensions["timeout"]["read"] == 600
        assert not {"thinking", "reasoning_effort"}.intersection(
            json.loads(request.content)
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"selected":[1]}'}}]}
        )

    monkeypatch.setattr(trial.llm, "now", lambda: now)
    monkeypatch.setattr(trial, "now", lambda: now)
    monkeypatch.setattr(trial.llm.condition, "wait", advance)
    monkeypatch.setattr(llm, "write_json", delayed_write)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        monkeypatch.setattr(llm, "_HTTP_CLIENT", client)
        assert trial.ask(tmp_path, "design", ("system", "test"))[1] is None
        trial.chat([], [], tmp_path / "writer", "turn_01")
    assert starts == pytest.approx([3, 5.1])
    assert [trial.windows[k][0][0] for k in ("plan", "gen")] == starts


@pytest.mark.parametrize(
    ("initial", "maximum", "interval"), [(8, 4, 1), (4, 17, 1), (4, 8, 0.9)]
)
def test_invalid_xmcp_limits(initial, maximum, interval):
    with pytest.raises(ValueError):
        XmcpGate(maximum, time.monotonic, initial=initial, interval=interval)


def test_sparse_trial_reopens_after_a_minute_of_successful_starts(monkeypatch):
    now = 0.0

    def advance(sec):
        nonlocal now
        now += sec

    gate = XmcpGate(8, lambda: now, initial=6, interval=13)
    monkeypatch.setattr(gate.condition, "wait", advance)
    with pytest.raises(httpx.HTTPStatusError), gate.request(lambda: None):
        httpx.Response(
            429, text="busy", request=httpx.Request("POST", "https://xmcp.invalid")
        ).raise_for_status()
    for i in range(5):
        with gate.request(lambda: None):
            assert now == 60 + i * 26 and gate.limit == 3
    assert gate.limit == 6 and gate.interval == 13
