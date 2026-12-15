"""Process-wide per-host request rate limit for the active modules.

The limit is a **project setting** (stored in the project database by
``pentool.services.host_limit`` and mirrored here, like the custom request
header). It caps how many requests per second Pentool may send to one host
from the scanning modules — Scanner, Intruder, Recon, Spider — regardless of
how many of them run at once and regardless of their per-module thread or
delay settings.

Why a shared scheduler instead of a per-module sleep: concurrency is spread
across aiohttp tasks inside a check, worker pools in the Scanner and Intruder,
and the Recon crawler. A per-request sleep inside one module does not bound
the total rate when two modules run together, and it does not keep the pace
even between workers. This module hands out "slots" (one per interval) per
host and the callers simply await their turn before sending.

This module is dependency-free (``utils`` must not import higher layers), so
reading/writing the project setting lives in ``pentool.services.host_limit``.
"""

from __future__ import annotations

import asyncio
import threading
import time
from urllib.parse import urlparse

_lock = threading.Lock()
#: Requests per second for one host; 0 disables the limit.
_limit_rps: float = 0.0
#: host -> monotonic time at which the next request may be sent.
_next_at: dict[str, float] = {}


def set_rate_limit(requests_per_second: float) -> None:
    """Set the process-wide per-host limit (``<= 0`` disables it)."""
    global _limit_rps
    try:
        value = float(requests_per_second)
    except (TypeError, ValueError):
        value = 0.0
    with _lock:
        _limit_rps = value if value > 0 else 0.0
        # A new limit starts with a fresh schedule: switching projects or saving a
        # value must not inherit a slot reserved under the old limit.
        _next_at.clear()


def get_rate_limit() -> float:
    """Current per-host limit in requests per second (0 = unlimited)."""
    with _lock:
        return _limit_rps


def reset() -> None:
    """Forget the limit and the schedule (tests, shutdown)."""
    global _limit_rps
    with _lock:
        _limit_rps = 0.0
        _next_at.clear()


def host_from_url(value: str) -> str:
    """Host part of a URL or a bare host, lowercase, without port or userinfo."""
    text = (value or "").strip()
    if not text:
        return ""
    if "://" in text:
        try:
            parsed = urlparse(text)
            return (parsed.hostname or "").lower()
        except ValueError:
            return ""
    host = text.split("/")[0]
    host = host.rsplit("@", 1)[-1]
    if host.startswith("["):
        # IPv6 literal: keep the bracketed host as written.
        return host.split("]")[0].strip("[]").lower()
    return host.split(":")[0].lower()


def _reserve(host: str, interval: float) -> float:
    """Book the next slot for *host*; return how long the caller has to wait."""
    with _lock:
        now = time.monotonic()
        slot = max(now, _next_at.get(host, 0.0))
        _next_at[host] = slot + interval
        return max(0.0, slot - now)


async def wait_for_slot(target: str) -> None:
    """Wait until a request to *target* (URL or host) is allowed by the limit.

    Fast path when no limit is set. The wait is done in short chunks so
    cancelling a worker (Stop) or closing the screen ends it promptly even at a
    very low limit such as one request per 30 seconds.
    """
    limit = get_rate_limit()
    if limit <= 0:
        return
    host = host_from_url(target)
    if not host:
        return
    deadline = time.monotonic() + _reserve(host, 1.0 / limit)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        await asyncio.sleep(min(remaining, 0.05))
