"""Unified streaming LLM client with channel-level credentials, semaphore gating, retry, and exact token accounting."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import threading
import time
from typing import Any, Callable, TypeVar

from eval_harness.schema import ChannelSpec, EndpointSpec, ModelSpec, TokenUsage

_T = TypeVar("_T")


class LLMAPIError(RuntimeError):
    """Raised ONLY when an upstream LLM API/network call exhausts its retry budget."""

    def __init__(
        self,
        message: str,
        *,
        usage: TokenUsage | None = None,
        cost_usd: float = 0.0,
    ) -> None:
        super().__init__(message)
        self.usage = usage
        self.cost_usd = cost_usd


class InsufficientBalanceError(LLMAPIError):
    """Raised immediately (without retrying) when an API account runs out of balance/quota."""


_BALANCE_PATTERNS = (
    "insufficient_quota",
    "insufficient_user_quota",
    "insufficient user quota",
    "insufficient_balance",
    "insufficient balance",
    "insufficient funds",
    "exceeded your current quota",
    "quota exceeded",
    "credit balance is too low",
    "payment required",
    "arrearage",
    "account balance",
    "out of credits",
    "billing hard limit",
    "配额不足",
    "余额不足",
    "账户欠费",
    "额度不足",
    "欠费",
)


def is_insufficient_balance_text(text: str) -> bool:
    low = text.lower()
    if any(p in low for p in _BALANCE_PATTERNS):
        return True
    return "quota" in low and ("not enough" in low or "insufficient" in low)


def is_insufficient_balance_error(exc: BaseException) -> bool:
    if getattr(exc, "status_code", None) == 402:
        return True
    parts = [str(exc)]
    body = getattr(exc, "body", None)
    if body is not None:
        parts.append(str(body))
    code = getattr(exc, "code", None)
    if code is not None:
        parts.append(str(code))
    return is_insufficient_balance_text(" ".join(parts))


class _RetryableStreamError(RuntimeError):
    """Internal marker for transient empty/incomplete/failed SSE streams."""


def build_openai_client(channel: ChannelSpec) -> tuple[Any, Any]:
    """Create one thread-safe (openai.OpenAI, httpx.Client) pair honoring both base_url and proxy."""
    import httpx
    import openai

    http_client = (
        httpx.Client(proxy=channel.proxy, timeout=channel.timeout_s, trust_env=False)
        if channel.proxy
        else httpx.Client(timeout=channel.timeout_s, trust_env=False)
    )
    kwargs: dict[str, Any] = {
        "api_key": channel.api_key,
        "http_client": http_client,
        "timeout": channel.timeout_s,
        "max_retries": 0,  # Retry explicitly with exact usage/backoff accounting
    }
    if channel.base_url:
        kwargs["base_url"] = channel.base_url
    return openai.OpenAI(**kwargs), http_client


def retryable_api_exceptions() -> tuple[type[BaseException], ...]:
    """Strict whitelist of transient API/network failures; programming bugs & 400/401/404 never retry."""
    import httpx
    import openai

    return (
        _RetryableStreamError,
        openai.APIConnectionError,
        openai.APITimeoutError,
        openai.RateLimitError,
        openai.InternalServerError,
        httpx.HTTPError,
    )


def is_retryable_api_exception(exc: BaseException, retryable: tuple[type[BaseException], ...] | None = None) -> bool:
    """Return True for transient network/5xx/stream errors, False for 4xx client errors and code bugs."""
    import openai

    if isinstance(exc, retryable or retryable_api_exceptions()):
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code >= 500 or exc.status_code == 429
    # Streaming SSE server errors raise bare openai.APIError (not APIStatusError / APIResponseValidationError).
    return isinstance(exc, openai.APIError) and not isinstance(exc, openai.APIResponseValidationError)


_CLIENT_POOL_LOCK = threading.Lock()
_SHARED_CLIENTS: dict[tuple[str, str | None, str | None, int, str], tuple[Any, Any]] = {}


def get_shared_openai_client(channel: ChannelSpec) -> Any:
    """Return a thread-safe shared openai.OpenAI client per channel configuration (reuses HTTP/TLS pool)."""
    key = (channel.name, channel.base_url, channel.proxy, channel.timeout_s, channel.api_key)
    with _CLIENT_POOL_LOCK:
        pair = _SHARED_CLIENTS.get(key)
        if pair is None:
            pair = build_openai_client(channel)
            _SHARED_CLIENTS[key] = pair
        return pair[0]


@dataclass
class _EndpointHealth:
    exhausted: bool = False
    exhausted_reason: str = ""
    cooldown_until: float = 0.0
    consecutive_failures: int = 0
    in_flight: int = 0


class EndpointPool:
    """Thread-safe multi-endpoint pool with dynamic concurrency spillover and seamless failover."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._health: dict[str, _EndpointHealth] = {}

    def _ep_key(self, ep: EndpointSpec) -> str:
        return f"{ep.channel.name}|{ep.model_id}|{ep.name}"

    def _state(self, ep: EndpointSpec) -> _EndpointHealth:
        k = self._ep_key(ep)
        st = self._health.get(k)
        if st is None:
            st = _EndpointHealth()
            self._health[k] = st
        return st

    def reset(self) -> None:
        with self._lock:
            self._health.clear()

    def mark_exhausted(self, ep: EndpointSpec, reason: str) -> None:
        with self._lock:
            st = self._state(ep)
            st.exhausted = True
            st.exhausted_reason = reason[:300]

    def mark_failure(self, ep: EndpointSpec, *, base_cooldown_s: float = 10.0, max_cooldown_s: float = 120.0) -> None:
        with self._lock:
            st = self._state(ep)
            st.consecutive_failures += 1
            cd = min(max_cooldown_s, base_cooldown_s * (2 ** (st.consecutive_failures - 1)))
            st.cooldown_until = max(st.cooldown_until, time.monotonic() + cd)

    def mark_success(self, ep: EndpointSpec) -> None:
        with self._lock:
            st = self._state(ep)
            st.consecutive_failures = 0
            st.cooldown_until = 0.0

    def acquire(
        self,
        endpoints: tuple[EndpointSpec, ...],
        *,
        exclude: set[str] | None = None,
        poll_interval_s: float = 0.05,
        max_wait_s: float = 300.0,
    ) -> EndpointSpec:
        """Pick a healthy endpoint with an immediately available concurrency slot (dynamic spillover)."""
        if not endpoints:
            raise RuntimeError("EndpointPool.acquire called with empty endpoints")
        excluded = exclude or set()
        deadline = time.monotonic() + max_wait_s

        while True:
            now = time.monotonic()
            with self._lock:
                non_exhausted = [ep for ep in endpoints if not self._state(ep).exhausted]
                if not non_exhausted:
                    reasons = "; ".join(f"{ep.name}: {self._state(ep).exhausted_reason}" for ep in endpoints)
                    raise InsufficientBalanceError(f"All endpoints exhausted balance: {reasons}")

                candidates = [ep for ep in non_exhausted if self._ep_key(ep) not in excluded]
                if not candidates:
                    candidates = non_exhausted

                healthy = [ep for ep in candidates if self._state(ep).cooldown_until <= now]
                if healthy:
                    # Prefer lower priority first, then fewer in-flight requests
                    ordered = sorted(healthy, key=lambda ep: (ep.priority, self._state(ep).in_flight))
                else:
                    # All candidates are in cooldown; pick the one whose cooldown expires soonest
                    ordered = sorted(candidates, key=lambda ep: (self._state(ep).cooldown_until, ep.priority))
                    soonest = self._state(ordered[0]).cooldown_until
                    if soonest > now and now < deadline:
                        wait_s = min(poll_interval_s * 4, soonest - now)
                        ordered = []
                    else:
                        wait_s = 0.0

                for ep in ordered:
                    sem = ep.semaphore or ep.channel.semaphore
                    if sem is None or sem.acquire(blocking=False):
                        self._state(ep).in_flight += 1
                        return ep

            if time.monotonic() >= deadline:
                # Fallback: block on the highest-priority non-exhausted endpoint
                ep = non_exhausted[0]
                sem = ep.semaphore or ep.channel.semaphore
                if sem is not None:
                    sem.acquire()
                with self._lock:
                    self._state(ep).in_flight += 1
                return ep
            time.sleep(wait_s if "wait_s" in locals() and wait_s > 0 else poll_interval_s)

    def release(self, ep: EndpointSpec) -> None:
        with self._lock:
            st = self._state(ep)
            if st.in_flight > 0:
                st.in_flight -= 1
        sem = ep.semaphore or ep.channel.semaphore
        if sem is not None:
            sem.release()

    def execute(
        self,
        endpoints: tuple[EndpointSpec, ...],
        fn: Callable[[EndpointSpec], _T],
        *,
        max_attempts: int = 4,
        model_name: str = "",
        usage_fn: Callable[[], tuple[TokenUsage, float]] | None = None,
    ) -> _T:
        """Run `fn(endpoint)` with automatic dynamic routing, transient-error failover, and per-endpoint balance isolation."""
        retryable = retryable_api_exceptions()
        total_attempts = max(max_attempts, len(endpoints) * 2)
        tried_failed: set[str] = set()
        last_err: BaseException | None = None

        for attempt in range(total_attempts):
            try:
                ep = self.acquire(endpoints, exclude=tried_failed)
            except InsufficientBalanceError as exc:
                if usage_fn is not None:
                    snap, cost = usage_fn()
                    raise InsufficientBalanceError(str(exc), usage=snap, cost_usd=cost) from exc
                raise

            sleep_s = 0.0
            try:
                result = fn(ep)
                self.mark_success(ep)
                return result
            except Exception as exc:
                if is_insufficient_balance_error(exc):
                    self.mark_exhausted(ep, str(exc))
                    tried_failed.add(self._ep_key(ep))
                    last_err = exc
                    with self._lock:
                        remaining = [e for e in endpoints if not self._state(e).exhausted]
                    if not remaining:
                        snap, cost = usage_fn() if usage_fn else (None, 0.0)
                        raise InsufficientBalanceError(
                            f"All endpoints for {model_name or ep.model_id} exhausted balance: {exc}",
                            usage=snap,
                            cost_usd=cost,
                        ) from exc
                    continue
                if not is_retryable_api_exception(exc, retryable):
                    raise
                self.mark_failure(ep)
                tried_failed.add(self._ep_key(ep))
                last_err = exc
                with self._lock:
                    untried_healthy = [
                        e for e in endpoints
                        if not self._state(e).exhausted
                        and self._ep_key(e) not in tried_failed
                        and self._state(e).cooldown_until <= time.monotonic()
                    ]
                if not untried_healthy and attempt + 1 < total_attempts:
                    tried_failed.clear()
                    sleep_s = min(30, 3 * (2 ** min(attempt, 4)))
            finally:
                self.release(ep)
            if sleep_s > 0:
                time.sleep(sleep_s)

        snap, cost = usage_fn() if usage_fn else (None, 0.0)
        raise LLMAPIError(
            f"LLMClient({model_name}) failed after {total_attempts} attempts across {len(endpoints)} endpoint(s): {last_err}",
            usage=snap,
            cost_usd=cost,
        ) from last_err


GLOBAL_ENDPOINT_POOL = EndpointPool()


class LLMClient:
    """Thread-safe streaming client with multi-endpoint dynamic spillover & automatic failover."""

    def __init__(
        self,
        model: ModelSpec,
        channel: ChannelSpec,
        *,
        pool: EndpointPool | None = None,
    ) -> None:
        self.model = model
        self.channel = channel
        self.pool = pool or GLOBAL_ENDPOINT_POOL
        if model.endpoints:
            self.endpoints = tuple(ep for ep in model.endpoints if ep.channel.api_key)
        elif channel.api_key:
            self.endpoints = (
                EndpointSpec(
                    name=f"{channel.name}:{model.model_id}",
                    channel=channel,
                    model_id=model.model_id,
                    api_type=model.api_type,
                    priority=0,
                    max_concurrency=channel.max_concurrency,
                    semaphore=channel.semaphore,
                ),
            )
        else:
            self.endpoints = ()
        if not self.endpoints:
            raise RuntimeError(
                f"Missing API key for channel '{channel.name}' (model '{model.name}'). "
                "Check .env or environment variables."
            )
        self.usage = TokenUsage()
        self._lock = threading.Lock()
        self._client = get_shared_openai_client(self.endpoints[0].channel)

    def __enter__(self) -> LLMClient:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        # Shared per-channel HTTP clients remain pooled across jobs for TLS/connection reuse.
        return None

    def _record(self, delta: TokenUsage) -> None:
        with self._lock:
            self.usage.add(delta)

    def usage_snapshot(self) -> TokenUsage:
        with self._lock:
            return TokenUsage(
                calls=self.usage.calls,
                prompt_tokens=self.usage.prompt_tokens,
                cached_tokens=self.usage.cached_tokens,
                completion_tokens=self.usage.completion_tokens,
                reasoning_tokens=self.usage.reasoning_tokens,
            )

    def cost_usd(self) -> float:
        with self._lock:
            return self.model.compute_cost_usd(self.usage)

    def complete(self, prompt: str, *, temperature: float = 0.0, max_tokens: int = 32768) -> str:
        """Single-turn streaming text completion with multi-endpoint dynamic routing & failover."""

        def _call(ep: EndpointSpec) -> str:
            client = get_shared_openai_client(ep.channel)
            if ep.api_type == "responses":
                stream = client.responses.create(
                    model=ep.model_id,
                    input=prompt,
                    stream=True,
                )
                final_resp = None
                parts: list[str] = []
                for ev in stream:
                    et = str(getattr(ev, "type", ""))
                    if et == "response.output_text.delta":
                        d = getattr(ev, "delta", None)
                        if d:
                            parts.append(d)
                    elif et in ("response.completed", "response.incomplete"):
                        final_resp = getattr(ev, "response", None)
                    elif et == "response.failed":
                        final_resp = getattr(ev, "response", None)
                        self._record_responses_usage(final_resp)
                        raise _RetryableStreamError(f"Responses API stream failed: {ev}")
                if final_resp is None:
                    raise _RetryableStreamError(f"Responses stream ended without terminal event from {ep.model_id}")
                self._record_responses_usage(final_resp)
                text = "".join(parts) or (getattr(final_resp, "output_text", "") if final_resp else "")
                if not text.strip():
                    raise _RetryableStreamError(f"Empty response from {ep.model_id}")
                return text

            effective_max_tokens = self.model.max_tokens if self.model.max_tokens is not None else max_tokens
            stream = client.chat.completions.create(
                model=ep.model_id,
                messages=[{"role": "user", "content": prompt}],
                temperature=temperature,
                max_tokens=effective_max_tokens,
                stream=True,
                stream_options={"include_usage": True},
            )
            parts = []
            usage_obj: Any = None
            saw_finish = False
            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage_obj = chunk.usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                if getattr(choices[0], "finish_reason", None):
                    saw_finish = True
                delta = getattr(choices[0], "delta", None)
                content = getattr(delta, "content", None) if delta is not None else None
                if content:
                    parts.append(content)
            self._record_chat_usage(usage_obj)
            text = "".join(parts)
            if not saw_finish or not text.strip():
                raise _RetryableStreamError(f"Incomplete or empty chat stream from {ep.model_id}")
            return text

        return self.pool.execute(
            self.endpoints,
            _call,
            max_attempts=self.channel.max_retries,
            model_name=self.model.name,
            usage_fn=lambda: (self.usage_snapshot(), self.cost_usd()),
        )

    def _record_responses_usage(self, final_resp: Any) -> None:
        u = getattr(final_resp, "usage", None) if final_resp is not None else None
        if u is None:
            self._record(TokenUsage(calls=1))
            return
        id_det = getattr(u, "input_tokens_details", None)
        od_det = getattr(u, "output_tokens_details", None)
        self._record(
            TokenUsage(
                calls=1,
                prompt_tokens=int(getattr(u, "input_tokens", 0) or 0),
                cached_tokens=int(getattr(id_det, "cached_tokens", 0) or 0) if id_det else 0,
                completion_tokens=int(getattr(u, "output_tokens", 0) or 0),
                reasoning_tokens=int(getattr(od_det, "reasoning_tokens", 0) or 0) if od_det else 0,
            )
        )

    def _record_chat_usage(self, usage_obj: Any) -> None:
        if usage_obj is None:
            self._record(TokenUsage(calls=1))
            return
        pd = getattr(usage_obj, "prompt_tokens_details", None)
        cd = getattr(usage_obj, "completion_tokens_details", None)
        self._record(
            TokenUsage(
                calls=1,
                prompt_tokens=int(getattr(usage_obj, "prompt_tokens", 0) or 0),
                cached_tokens=int(getattr(pd, "cached_tokens", 0) or 0) if pd else 0,
                completion_tokens=int(getattr(usage_obj, "completion_tokens", 0) or 0),
                reasoning_tokens=int(getattr(cd, "reasoning_tokens", 0) or 0) if cd else 0,
            )
        )
