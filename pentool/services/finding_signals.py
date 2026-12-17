"""Confirmed findings as a prioritisation signal.

P2.1 of the discovery-modernization plan: AI ranking advises what to check
first, and the signal it learns from is what the scanner already confirmed in
this project — rows of ``vulnerabilities`` with ``false_positive = 0``. Marking
a finding as a false positive removes it from the signal.

Read-only: this module never writes the project database.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

import aiosqlite

from pentool.core.logging import get_logger
from pentool.utils.aiosql_daemon import make_aiosqlite_daemon

logger = get_logger(__name__)

__all__ = ["load_confirmed_findings"]


async def load_confirmed_findings(db_path: str, *, limit: int = 200) -> list[dict]:
    """Return confirmed (non-false-positive) findings of the project database.

    Each row is a compact dict::

        {"host": "example.com", "path": "/admin", "type": "xss",
         "severity": "high", "parameter": "q"}

    A missing/foreign database or a schema without the table degrades to an
    empty list with a warning: ranking is optional and must not break Recon.
    """
    path = str(db_path or "")
    if not path or not Path(path).is_file():
        return []
    connection = aiosqlite.connect(path)
    make_aiosqlite_daemon(connection)
    try:
        db = await connection
        try:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """SELECT host, url, type, severity, parameter
                   FROM vulnerabilities
                   WHERE false_positive = 0
                   ORDER BY timestamp DESC, id DESC
                   LIMIT ?""",
                (max(1, int(limit)),),
            ) as cursor:
                rows = await cursor.fetchall()
        finally:
            await db.close()
    except Exception:  # noqa: BLE001 — the signal is optional, Recon still runs
        logger.warning("finding_signals: confirmed findings not loaded from %s", path, exc_info=True)
        return []

    out: list[dict] = []
    for row in rows:
        host = str(row["host"] or "").strip().lower()
        url = str(row["url"] or "")
        path_value = urlparse(url).path or "/"
        if not host:
            continue
        out.append(
            {
                "host": host,
                "path": path_value,
                "type": str(row["type"] or ""),
                "severity": str(row["severity"] or ""),
                "parameter": str(row["parameter"] or ""),
            }
        )
    return out
