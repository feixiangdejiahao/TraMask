"""One request clock across planning and writing threads of an online trial."""

import json
import math
import threading
import time
from contextlib import contextmanager
from email.utils import parsedate_to_datetime

import httpx


def retry_after(response):
    value = response.headers.get("Retry-After", "").strip()
    if value.isdecimal():
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return 60


def budget_exhausted(response):
    if response.status_code == 402:
        return True
    try:
        body = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False
    error = body.get("error") if isinstance(body, dict) else None
    return isinstance(error, dict) and any(
        error.get(key)
        in ("budget_exceeded", "insufficient_balance_error", "insufficient_quota")
        for key in ("type", "code")
    )


class XmcpGate:
    """Limit new starts, never resubmit a failed request."""

    def __init__(self, maximum, now, *, initial, interval):
        if not 1 <= initial <= maximum <= 16:
            raise ValueError("XMCP requires 1 <= initial <= maximum <= 16")
        if not math.isfinite(interval) or interval < 1:
            raise ValueError("EVIWEAVE_XMCP_INTERVAL must be at least one second")
        self.maximum = maximum
        self.now = now
        self.condition = threading.Condition()
        self.limit = initial
        self.interval = self.minimum_interval = interval
        # A minute of starts at the requested rate, capped at twenty.
        # At very low rates, still require several successful replies.
        self.recovery = min(20, max(3, math.ceil(60 / interval)))
        self.active = self.successes = 0
        self.next_start = self.cooldown = 0
        self.stopped = False
        self.events = []

    @contextmanager
    def request(self, record):
        with self.condition:
            while True:
                if self.stopped:
                    raise httpx.HTTPError("XMCP budget exhausted, request not sent")
                now = self.now()
                delay = max(self.next_start, self.cooldown) - now
                if self.active >= self.limit:
                    self.condition.wait()
                elif delay > 0:
                    self.condition.wait(delay)
                else:
                    # Start the clock after writing the payload. Slow serialization
                    # must not consume the gap before the next thread can send.
                    record()
                    start = self.now()
                    self.active += 1
                    self.next_start = start + self.interval
                    break
        success, error = False, None
        try:
            yield start
            success = True
        except httpx.HTTPStatusError as exc:
            error = exc.response
            raise
        finally:
            self.finish(success, error)

    def finish(self, success, error):
        with self.condition:
            self.active -= 1
            now = self.now()
            if error is not None and error.status_code in (402, 429):
                if budget_exhausted(error):
                    self.stopped = True
                    self.events.append({"at": now, "reason": "budget_exhausted"})
                else:
                    if now >= self.cooldown:
                        self.limit = max(1, self.limit // 2)
                        self.interval = min(
                            8 * self.minimum_interval, self.interval * 2
                        )
                    self.successes = 0
                    self.cooldown = max(
                        self.cooldown, now + retry_after(error), now + self.interval
                    )
                    self.events.append(
                        {
                            "at": now,
                            "reason": "throttled",
                            "resume": self.cooldown,
                            "limit": self.limit,
                            "interval": self.interval,
                        }
                    )
            elif success and not self.stopped and now >= self.cooldown:
                self.successes += 1
                if self.successes == self.recovery and (
                    self.limit < self.maximum or self.interval > self.minimum_interval
                ):
                    self.limit = min(self.maximum, self.limit * 2)
                    self.interval = max(self.minimum_interval, self.interval / 2)
                    self.successes = 0
                    self.events.append(
                        {
                            "at": now,
                            "reason": f"{self.recovery}_successes",
                            "limit": self.limit,
                            "interval": self.interval,
                        }
                    )
            self.condition.notify_all()
