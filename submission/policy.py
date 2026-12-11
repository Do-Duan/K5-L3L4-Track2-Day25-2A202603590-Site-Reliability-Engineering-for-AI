"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls the hooks
below on every request. The starter version runs, but it is naive on purpose:
no retry, no circuit breaker, no per-tenant limit, no load shedding. Measure
it first (`make baseline`, `make chaos`), then improve one hook at a time and
measure again. Keep every change you can justify with a number.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",  # smaller model, 12 slots; used when main fails or its breaker is open
    "max_attempts": 3,               # total tries per model (1 = no retry)
    "request_timeout_s": 10.0,       # per provider call
    "max_inflight": 12,              # 6 decode slots + ~6 queued: queue wait ~ 6 x 0.40 s / 6 = 0.4 s, TTFT stays < 800 ms (C)
    "tenant_rate_per_s": 10.0,       # ~2/3 of provider capacity (6 slots / 0.40 s = 15 req/s): one tenant can never fill it alone (C)
    "tenant_burst": 15,              # 1.5 s of the rate: a normal ~8-9 req/s tenant is never throttled by Poisson bursts (C)
    "breaker_failure_threshold": 5,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 2.0,          # how long the breaker stays open (B)
    "backoff_base_s": 0.05,          # full-jitter base for retry n: U(0, min(cap, base*2^(n-1))) (B)
    "backoff_cap_s": 0.25,           # upper bound of the jitter window, keeps retries inside the TTFT SLO (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    `retry_after_s` is the provider's `retry-after` header when it sent a 429,
    else None. TODO: exponential backoff with full jitter, honour retry-after,
    and cap the delay so a retry never blows the TTFT SLO on its own.

    Full jitter (AWS): sleep = U(0, min(cap, base * 2^(attempt-1))). 503s from the
    provider return immediately (no slot taken), so a short, spread-out wait is
    enough and never eats the 800 ms TTFT budget by itself. If the provider sent
    `retry-after`, we never come back earlier than it asked.
    """
    base = CONFIG["backoff_base_s"]
    cap = CONFIG["backoff_cap_s"]
    delay = rng.uniform(0.0, min(cap, base * (2 ** (attempt - 1))))
    if retry_after_s is not None:
        delay = max(delay, float(retry_after_s))
    return delay


def is_retryable(status: int) -> bool:
    """Which provider statuses are worth retrying? TODO: decide and justify."""
    return status in (500, 502, 503, 504)


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """TODO: closed -> open after N consecutive failures -> half-open after
    `reset_s` (let one probe through) -> closed on success / open on failure.
    The starter never opens, so every request keeps hammering a dead model.

    closed    : every call allowed; `failure_threshold` consecutive failures -> open.
    open      : calls refused (gateway goes straight to the fallback model) until
                `reset_s` has passed -> half-open.
    half-open : exactly one probe is let through; success -> closed, failure ->
                open again for another `reset_s`.
    Thread-safe: the gateway calls allow()/record() from many threads at once."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.failures = 0
        self.opened_at = 0.0
        self.probe_out = False
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                if now() - self.opened_at < self.reset_s:
                    return False
                self.state = "half_open"
                self.probe_out = False
            # half-open: only one probe at a time
            if self.probe_out:
                return False
            self.probe_out = True
            return True

    def record(self, success: bool) -> None:
        with self.lock:
            if self.state == "half_open":
                if success:
                    self.state, self.failures = "closed", 0
                else:
                    self._open()
            elif self.state == "closed":
                if success:
                    self.failures = 0
                else:
                    self.failures += 1
                    if self.failures >= self.failure_threshold:
                        self._open()
            # open: late results of calls started before the trip are ignored

    def _open(self) -> None:
        self.state = "open"
        self.opened_at = now()
        self.failures = 0
        self.probe_out = False


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Requests-per-second limit for one tenant. The starter allows everything.
    TODO: refill `rate_per_s` tokens per second up to `burst`; take one per
    request; must be thread-safe (the gateway is multi-threaded)."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = rate_per_s
        self.burst = burst
        self.lock = threading.Lock()
        self.tokens = float(burst)   # start full: a quiet tenant may burst right away
        self.ts = now()

    def allow(self) -> bool:
        with self.lock:
            t = now()
            self.tokens = min(float(self.burst), self.tokens + (t - self.ts) * self.rate_per_s)
            self.ts = t
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Called before a request is admitted. Return True to answer 503 now
    (fast failure) instead of queueing a request that will miss the SLO anyway.
    `inflight` = requests currently inside the gateway; `recent_p95_ttft_ms` =
    p95 TTFT of the last ~50 completed requests (None until enough data).
    TODO: shed on CONFIG["max_inflight"] and/or on latency.

    Shed on concurrency only. With S = 6 decode slots and service time W ~ 0.4 s,
    a request admitted behind (inflight - S) others waits about
    (inflight - S) * W / S before its own ~0.12 s prefill, so capping inflight
    caps the queueing part of TTFT. Latency is not used on its own: the window
    only refreshes on successful completions, so "shed while p95 is high" could
    shed everything and never see p95 come down again."""
    return inflight >= CONFIG["max_inflight"]


def now() -> float:
    return time.monotonic()
