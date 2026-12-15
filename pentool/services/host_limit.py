"""Project-scoped per-host request rate limit.

Stored in the project database (``project_settings`` under one JSON value) and
mirrored into :mod:`pentool.utils.rate_limit`, which is what the scanning
modules (Scanner, Intruder, Recon, Spider) read before every target request.
One setting for the whole project: opening another project replaces the
active limit, saving in Settings applies it immediately.

The value is ``{"enabled": bool, "requests_per_second": float}``. A
non-positive rate means "no limit"; the Settings field accepts decimals (0.5 =
one request every two seconds).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from pentool.core.logging import get_logger
from pentool.services import project_settings
from pentool.utils import rate_limit as _active

logger = get_logger(__name__)

#: Key inside ``project_settings`` (the value is a JSON object).
SETTING_KEY = "host_rate_limit"

#: Upper bound for the field: above this the limiter is indistinguishable from
#: "unlimited" and only misconfiguration remains.
MAX_REQUESTS_PER_SECOND = 1000.0


@dataclass(frozen=True)
class HostRateLimit:
    """Enabled flag and the request rate for one host."""

    enabled: bool = False
    requests_per_second: float = 0.0

    def is_active(self) -> bool:
        return bool(self.enabled and self.requests_per_second > 0)

    def as_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "requests_per_second": self.requests_per_second}


def validate(requests_per_second: float) -> str | None:
    """Return a human-readable problem, or ``None`` when the rate is usable."""
    try:
        value = float(requests_per_second)
    except (TypeError, ValueError):
        return "requests per second must be a number"
    if value <= 0:
        return "requests per second must be greater than 0 (disable the limit instead of setting 0)"
    if value > MAX_REQUESTS_PER_SECOND:
        return f"requests per second must not exceed {MAX_REQUESTS_PER_SECOND:g}"
    return None


def _parse(raw: str | None) -> HostRateLimit:
    if not raw:
        return HostRateLimit()
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        logger.warning("host rate limit setting is not valid JSON — ignored: %s", exc)
        return HostRateLimit()
    if not isinstance(data, dict):
        logger.warning("host rate limit setting is not an object — ignored")
        return HostRateLimit()
    try:
        rate = float(data.get("requests_per_second") or 0)
    except (TypeError, ValueError):
        rate = 0.0
    limit = HostRateLimit(enabled=bool(data.get("enabled", False)), requests_per_second=rate)
    if limit.enabled and validate(limit.requests_per_second):
        logger.warning("host rate limit setting is invalid — ignored")
        return HostRateLimit()
    return limit


def apply(limit: HostRateLimit) -> None:
    """Make *limit* the process-wide per-host limit (0 when disabled)."""
    _active.set_rate_limit(limit.requests_per_second if limit.is_active() else 0.0)


def active_limit_text() -> str:
    """One log line describing the per-host limit currently in force.

    The owner asked to see the limit in the run log of every module that
    honours it (Recon, Scanner): a run that hits the target at 1 req/s instead
    of 20 looks like a slowdown, and nothing on screen explained why.
    """
    rate = _active.get_rate_limit()
    if rate and rate > 0:
        return f"per-host limit: {rate:g} req/s (Settings → Network)"
    return "per-host limit: unlimited"


async def read(db_path: str) -> HostRateLimit:
    """Read the project's limit without applying it (UI prefill path)."""
    raw = await project_settings.get_setting(db_path, SETTING_KEY, None) if db_path else None
    return _parse(raw)


async def save(db_path: str, limit: HostRateLimit) -> None:
    """Persist *limit* in the project database and apply it immediately."""
    if not db_path:
        raise ValueError("no project is open")
    if limit.enabled:
        problem = validate(limit.requests_per_second)
        if problem:
            raise ValueError(problem)
    clean = HostRateLimit(bool(limit.enabled), float(limit.requests_per_second))
    await project_settings.set_setting(db_path, SETTING_KEY, json.dumps(clean.as_dict(), ensure_ascii=False))
    apply(clean)


async def load_and_apply(db_path: str) -> HostRateLimit:
    """Load the limit for *db_path* and make it active.

    Called on project switch, app startup and before a CLI/headless scan so a
    command-line run honours the same project setting as the TUI.
    """
    limit = await read(db_path)
    apply(limit)
    return limit
