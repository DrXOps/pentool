"""CrawlCache — persisted spider crawl results per host (project DB).

The crawler kept its last result in a process-level dict (`SpiderAPI._last_results`),
so after a restart the Scanner and Target crawled the same host again even though
the project's SiteMap still knew every page. The result of a crawl is stored as
JSON in the project's `crawl_cache` table, keyed by host and carrying the crawl
timestamp for TTL invalidation.

The storage layer knows nothing about the spider's dataclasses: it stores the
payload dict the API layer hands it (see `SpiderAPI`), which keeps this module
below `modules/` in the layer order.

Auth headers learned during a crawl are deliberately NOT stored here.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from pentool.core.logging import get_logger
from pentool.storage.base_sqlite_storage import BaseSqliteStorage

logger = get_logger(__name__)


class CrawlCache(BaseSqliteStorage):
    """CRUD for the `crawl_cache` table of one project database."""

    def __init__(self, db_path: str = "") -> None:
        super().__init__(db_path=db_path)

    async def init_db(self, path: str) -> None:
        await self._connect(path)
        from pentool.core.db_schema import _SCHEMA

        await self._db.executescript(_SCHEMA)
        await self._db.commit()

    async def save_payload(self, host: str, payload: dict[str, Any]) -> bool:
        """Upsert one host's crawl payload and commit it."""
        host = (host or "").strip().lower()
        if not host or not await self.ensure_open():
            return False
        data = json.dumps(payload, ensure_ascii=False)
        db = self._db
        await db.execute(
            """INSERT INTO crawl_cache (host, crawled_at, result)
               VALUES (?, strftime('%Y-%m-%d %H:%M:%f', 'now'), ?)
               ON CONFLICT(host) DO UPDATE SET
                   crawled_at = strftime('%Y-%m-%d %H:%M:%f', 'now'),
                   result = excluded.result""",
            (host, data),
        )
        await db.commit()
        return True

    async def load_payload(self, host: str, max_age_seconds: float | None = None) -> dict[str, Any] | None:
        """The cached crawl payload for *host*, or None when missing/too old."""
        host = (host or "").strip().lower()
        if not host or not await self.ensure_open():
            return None
        db = self._db
        async with db.execute("SELECT crawled_at, result FROM crawl_cache WHERE host = ?", (host,)) as cursor:
            row = await cursor.fetchone()
        if not row:
            return None
        crawled_at_raw, payload_raw = row[0], row[1]
        if max_age_seconds is not None:
            try:
                crawled_at = datetime.fromisoformat(str(crawled_at_raw))
            except (TypeError, ValueError):
                logger.warning("crawl cache: bad timestamp for %s: %r", host, crawled_at_raw, exc_info=True)
                return None
            if crawled_at.tzinfo is None:
                crawled_at = crawled_at.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - crawled_at).total_seconds()
            if age > max_age_seconds:
                return None
        try:
            payload = json.loads(payload_raw)
        except (TypeError, ValueError):
            logger.warning("crawl cache: stored result for %s is not JSON", host, exc_info=True)
            return None
        return payload if isinstance(payload, dict) else None
