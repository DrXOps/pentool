"""Sent / Received counters for the OAST collaborator (D2).

Sent is accumulated in memory (``bump_sent`` from ``OOBHelper.get_url``) and
flushed once per scan into the project setting ``oast_counters`` as
``{"sent": int, "received": int}``; Received is monotonic (worker interaction
ids only grow).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading

from pentool.services.project_settings import get_setting, set_setting

logger = logging.getLogger(__name__)

COUNTERS_KEY = "oast_counters"

_lock = threading.Lock()
_pending_sent = 0
_flush_locks: dict[tuple[int, str], asyncio.Lock] = {}


def _flush_lock(db_path: str) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), db_path)
    lock = _flush_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _flush_locks[key] = lock
    return lock


def _as_count(value: object) -> int:
    try:
        return max(0, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def bump_sent(n: int = 1) -> None:
    """Accumulate one (or *n*) sent OOB payload(s) in memory (no I/O)."""
    global _pending_sent
    if isinstance(n, int) and not isinstance(n, bool):
        amount = max(0, n)
    else:
        # OOBHelper calls the counter as counter("sent") — any tag means +1.
        amount = 1
    if amount <= 0:
        return
    with _lock:
        _pending_sent += amount


def take_pending_sent() -> int:
    """Return and reset the accumulated sent count."""
    global _pending_sent
    with _lock:
        value = _pending_sent
        _pending_sent = 0
        return value


def _restore_pending_sent(amount: int) -> None:
    global _pending_sent
    if amount <= 0:
        return
    with _lock:
        _pending_sent += amount


async def read(db_path: str) -> tuple[int, int]:
    """Read ``(sent, received)`` from the project settings; broken data is (0, 0)."""
    if not db_path:
        return 0, 0
    try:
        raw = await get_setting(db_path, COUNTERS_KEY, None)
    except Exception:  # noqa: BLE001 - counters are decoration, never fatal
        logger.debug("oast counters: read failed", exc_info=True)
        return 0, 0
    if not raw:
        return 0, 0
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        logger.debug("oast counters: stored value is not valid JSON")
        return 0, 0
    if not isinstance(data, dict):
        return 0, 0
    return _as_count(data.get("sent")), _as_count(data.get("received"))


async def flush(
    db_path: str,
    *,
    sent_add: int | None = None,
    received: int | None = None,
) -> tuple[int, int]:
    """Persist the counters: add sent, raise received monotonically."""
    if not db_path:
        return 0, 0
    async with _flush_lock(db_path):
        old_sent, old_received = await read(db_path)
        took_pending = sent_add is None
        add = 0
        try:
            add = take_pending_sent() if took_pending else max(0, int(sent_add))
            new_sent = old_sent + add
            new_received = old_received if received is None else max(old_received, _as_count(received))
            await set_setting(
                db_path,
                COUNTERS_KEY,
                json.dumps({"sent": new_sent, "received": new_received}),
            )
        except Exception:  # noqa: BLE001 - a failed counter write must not fail the scan
            logger.warning("oast counters: flush failed for %s", db_path, exc_info=True)
            if took_pending:
                _restore_pending_sent(add)
            return old_sent, old_received
        return new_sent, new_received


__all__ = ["COUNTERS_KEY", "bump_sent", "flush", "read", "take_pending_sent"]
