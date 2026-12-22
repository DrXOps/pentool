"""HttpStorage — SQLite storage for HTTP requests/responses."""

from __future__ import annotations

import json
import time
from pathlib import Path
from sqlite3 import OperationalError, ProgrammingError
from typing import Any
from urllib.parse import urlparse

from pentool.collections.filter_predicate import FilterSpec
from pentool.core.logging import get_logger
from pentool.storage.base_sqlite_storage import BaseSqliteStorage
from pentool.storage.large_body_handler import THRESHOLD as _LARGE_BODY_THRESHOLD

logger = get_logger(__name__)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp         REAL    NOT NULL,
    host              TEXT    NOT NULL DEFAULT '',
    method            TEXT    NOT NULL DEFAULT '',
    url               TEXT    NOT NULL DEFAULT '',
    has_params        INTEGER NOT NULL DEFAULT 0,
    edited            INTEGER NOT NULL DEFAULT 0,
    status_code       INTEGER,
    length            INTEGER,
    mime_type         TEXT,
    extension         TEXT,
    is_websocket      INTEGER NOT NULL DEFAULT 0,
    request_headers   TEXT,
    response_headers  TEXT,
    request_body      TEXT,
    response_body     TEXT,
    request_body_ref  TEXT,
    response_body_ref TEXT,
    comment           TEXT    DEFAULT '',
    tags              TEXT    DEFAULT '',
    color             TEXT    DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_host   ON requests(host);
CREATE INDEX IF NOT EXISTS idx_status ON requests(status_code);
CREATE INDEX IF NOT EXISTS idx_ts     ON requests(timestamp);
CREATE INDEX IF NOT EXISTS idx_method ON requests(method);
CREATE INDEX IF NOT EXISTS idx_ws     ON requests(is_websocket);
CREATE VIRTUAL TABLE IF NOT EXISTS requests_fts
    USING fts5(url, host, request_body, response_body,
               content='requests', content_rowid='id');

CREATE TRIGGER IF NOT EXISTS requests_ai AFTER INSERT ON requests BEGIN
    INSERT INTO requests_fts(rowid, url, host, request_body, response_body)
    VALUES (new.id, new.url, new.host,
            COALESCE(new.request_body, ''),
            COALESCE(new.response_body, ''));
END;
CREATE TRIGGER IF NOT EXISTS requests_ad AFTER DELETE ON requests BEGIN
    INSERT INTO requests_fts(requests_fts, rowid, url, host, request_body, response_body)
    VALUES ('delete', old.id, old.url, old.host,
            COALESCE(old.request_body, ''),
            COALESCE(old.response_body, ''));
END;
CREATE TRIGGER IF NOT EXISTS requests_au AFTER UPDATE ON requests BEGIN
    INSERT INTO requests_fts(requests_fts, rowid, url, host, request_body, response_body)
    VALUES ('delete', old.id, old.url, old.host,
            COALESCE(old.request_body, ''),
            COALESCE(old.response_body, ''));
    INSERT INTO requests_fts(rowid, url, host, request_body, response_body)
    VALUES (new.id, new.url, new.host,
            COALESCE(new.request_body, ''),
            COALESCE(new.response_body, ''));
END;
"""


class HttpStorage(BaseSqliteStorage):
    """Async SQLite storage for HTTP records.

    Lifecycle:
        storage = HttpStorage()
        await storage.init_db("~/.config/pentool/history.db")
        row_id = await storage.add_request(req, resp)
        ...
        await storage.close()
    """

    async def init_db(self, path: str) -> None:
        """Open/create the database and apply the schema."""
        # BaseSqliteStorage._connect() opens self._db, sets self._db_path,
        # and applies the shared PRAGMAs (foreign_keys/WAL/busy_timeout)
        # common to every storage class — schema/migrations below are
        # HttpStorage-specific on top of that.
        await self._connect(path)
        logger.debug("HttpStorage: init_db at %s", self._db_path)
        await self._db.executescript(_SCHEMA)
        # Migrations: add new columns if missing (safe to run on each startup)
        for migration in [
            "ALTER TABLE requests ADD COLUMN is_websocket INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE requests ADD COLUMN comment TEXT DEFAULT ''",
            "ALTER TABLE requests ADD COLUMN tags TEXT DEFAULT ''",
            "ALTER TABLE requests ADD COLUMN color TEXT DEFAULT ''",
        ]:
            try:
                await self._db.execute(migration)
                await self._db.commit()
            except (OperationalError, ProgrammingError):
                pass  # column already exists
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.execute("PRAGMA cache_size=-32000")  # 32 MB cache
        await self._db.commit()

    async def switch_db(self, path: str) -> None:
        logger.info("HttpStorage: switch_db called for %s", path)
        await super().switch_db(path)
        # Log the count of existing records after switching
        try:
            count = await self._db.execute("SELECT COUNT(*) FROM requests")
            row = await count.fetchone()
            total = row[0] if row else 0
            logger.info("HttpStorage: switched to %s, found %d existing records", path, total)
        except Exception:
            # Row count after the switch failed: the DB itself is open,
            # but the number will be missing from the journal — a degradation.
            logger.warning("HttpStorage: could not count records after switch", exc_info=True)

    async def add_request(self, req: Any, resp: Any = None, is_websocket: bool = False) -> int:
        assert self._db, "init_db() not called"

        url = getattr(req, "url", "") or ""
        parsed = urlparse(url)
        host = parsed.netloc or getattr(req, "headers", {}).get("Host", "")
        method = getattr(req, "method", "") or ""
        has_params = 1 if parsed.query else 0
        ext = Path(parsed.path).suffix.lstrip(".").lower() if parsed.path else ""
        mime_type = ""

        req_headers = getattr(req, "headers", {}) or {}
        req_body = getattr(req, "body", None)
        if isinstance(req_body, bytes):
            req_body = req_body.decode("utf-8", errors="replace")

        resp_headers: dict = {}
        resp_body: str | None = None
        status_code: int | None = None
        length: int | None = None

        if resp is not None:
            resp_headers = dict(getattr(resp, "headers", {}) or {})
            status_code = getattr(resp, "status", None)
            rb = getattr(resp, "body", None)
            if isinstance(rb, bytes):
                rb = rb.decode("utf-8", errors="replace")
            resp_body = rb
            length = len(resp_body) if resp_body else 0
            ct = resp_headers.get("Content-Type", resp_headers.get("content-type", ""))
            mime_type = ct.split(";")[0].strip()

        # Large bodies → write to disk
        req_body_ref: str | None = None
        resp_body_ref: str | None = None

        if req_body and len(req_body) > _LARGE_BODY_THRESHOLD:
            req_body_ref = "__large__"  # will be replaced after INSERT
            req_body_store = None
        else:
            req_body_store = req_body

        if resp_body and len(resp_body) > _LARGE_BODY_THRESHOLD:
            resp_body_ref = "__large__"
            resp_body_store = None
        else:
            resp_body_store = resp_body

        async with self._db.execute(
            """INSERT INTO requests
               (timestamp, host, method, url, has_params, status_code, length,
                mime_type, extension, is_websocket, request_headers, response_headers,
                request_body, response_body, request_body_ref, response_body_ref)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                time.time(),
                host,
                method,
                url,
                has_params,
                status_code,
                length,
                mime_type,
                ext,
                1 if is_websocket else 0,
                json.dumps(dict(req_headers)),
                json.dumps(resp_headers),
                req_body_store,
                resp_body_store,
                None,
                None,
            ),
        ) as cur:
            row_id = cur.lastrowid

        # Step 1: commit immediately after INSERT — row_id is locked.
        # If the process crashes after this during file writes — the row exists in DB
        # with ref=NULL. No situation of "file exists, row does not".
        await self._db.commit()

        # Save large bodies with the real row_id
        from pentool.storage.large_body_handler import LargeBodyHandler

        if req_body_ref == "__large__" and req_body:
            ref = LargeBodyHandler.store(row_id, "req", req_body.encode())
            await self._db.execute("UPDATE requests SET request_body_ref=? WHERE id=?", (ref, row_id))
        if resp_body_ref == "__large__" and resp_body:
            ref = LargeBodyHandler.store(row_id, "resp", resp_body.encode())
            await self._db.execute("UPDATE requests SET response_body_ref=? WHERE id=?", (ref, row_id))

        # Step 2: commit UPDATE if there were large bodies
        if (req_body_ref == "__large__" and req_body) or (resp_body_ref == "__large__" and resp_body):
            await self._db.commit()
        logger.debug(
            "HttpStorage: add_request saved row_id=%d (%s %s, ws=%s, status=%s)",
            row_id,
            method,
            url,
            is_websocket,
            status_code,
        )
        return row_id

    async def update_response(self, row_id: int, resp: Any) -> None:
        assert self._db
        resp_headers = dict(getattr(resp, "headers", {}) or {})
        status_code = getattr(resp, "status", None)
        rb = getattr(resp, "body", None)
        if isinstance(rb, bytes):
            rb = rb.decode("utf-8", errors="replace")
        length = len(rb) if rb else 0
        ct = resp_headers.get("Content-Type", resp_headers.get("content-type", ""))
        mime_type = ct.split(";")[0].strip()

        # Large response body → write to disk (analogous to add_request)
        resp_body_store: str | None = None
        resp_body_ref: str | None = None
        if rb and len(rb) > _LARGE_BODY_THRESHOLD:
            resp_body_ref = "__large__"
            resp_body_store = None
        else:
            resp_body_store = rb

        await self._db.execute(
            """UPDATE requests SET
               status_code=?, length=?, mime_type=?,
               response_headers=?, response_body=?, response_body_ref=?
               WHERE id=?""",
            (status_code, length, mime_type, json.dumps(resp_headers), resp_body_store, None, row_id),
        )
        await self._db.commit()

        # Save large body with the real row_id
        if resp_body_ref == "__large__" and rb:
            from pentool.storage.large_body_handler import LargeBodyHandler

            ref = LargeBodyHandler.store(row_id, "resp", rb.encode())
            await self._db.execute("UPDATE requests SET response_body_ref=? WHERE id=?", (ref, row_id))
            await self._db.commit()
        logger.debug("HttpStorage: update_response row_id=%d status=%s", row_id, status_code)

    async def update_request(self, row_id: int, req: Any) -> None:
        """Persist the (possibly edited) request columns of an existing row.

        The row is created at capture time (add_request); when the user edits an
        intercepted request before Forward, the proxy mutates the same
        InterceptedRequest object, and this writes those values back. Response
        columns are left to update_response().
        """
        assert self._db
        url = getattr(req, "url", "") or ""
        parsed = urlparse(url)
        req_headers = dict(getattr(req, "headers", {}) or {})
        host = parsed.netloc or req_headers.get("Host", "")
        method = getattr(req, "method", "") or ""
        has_params = 1 if parsed.query else 0
        ext = Path(parsed.path).suffix.lstrip(".").lower() if parsed.path else ""
        req_body = getattr(req, "body", None)
        if isinstance(req_body, bytes):
            req_body = req_body.decode("utf-8", errors="replace")

        async with self._db.execute(
            "SELECT request_body_ref FROM requests WHERE id=?",
            (row_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            # The row may have been deleted by a concurrent Drop — silent no-op.
            logger.debug("HttpStorage: update_request row_id=%d missing — skipped", row_id)
            return
        old_ref = row[0]

        from pentool.storage.large_body_handler import LargeBodyHandler

        req_body_store: str | None = req_body
        req_body_ref: str | None = None
        if req_body and len(req_body) > _LARGE_BODY_THRESHOLD:
            req_body_ref = LargeBodyHandler.store(row_id, "req", req_body.encode())
            req_body_store = None

        await self._db.execute(
            """UPDATE requests SET
               method=?, url=?, host=?, has_params=?, extension=?,
               request_headers=?, request_body=?, request_body_ref=?, edited=1
               WHERE id=?""",
            (
                method,
                url,
                host,
                has_params,
                ext,
                json.dumps(req_headers),
                req_body_store,
                req_body_ref,
                row_id,
            ),
        )
        await self._db.commit()

        if old_ref and old_ref != req_body_ref:
            LargeBodyHandler.delete(old_ref)
        logger.debug("HttpStorage: update_request row_id=%d (%s %s)", row_id, method, url)

    async def delete(self, row_id: int) -> None:
        assert self._db
        # Delete bodies from disk
        async with self._db.execute(
            "SELECT request_body_ref, response_body_ref FROM requests WHERE id=?",
            (row_id,),
        ) as cur:
            row = await cur.fetchone()
        if row:
            from pentool.storage.large_body_handler import LargeBodyHandler

            if row["request_body_ref"]:
                LargeBodyHandler.delete(row["request_body_ref"])
            if row["response_body_ref"]:
                LargeBodyHandler.delete(row["response_body_ref"])

        await self._db.execute("DELETE FROM requests WHERE id=?", (row_id,))
        await self._db.commit()

    async def get_metadata_batch(
        self,
        offset: int = 0,
        limit: int = 200,
        filters: FilterSpec | None = None,
        order_by: str = "id",
        desc: bool = True,
    ) -> list[dict]:
        assert self._db
        where, params = self._build_where(filters)
        direction = "DESC" if desc else "ASC"
        # Validate order_by against injection
        valid_cols = {"id", "timestamp", "host", "method", "url", "status_code", "length", "mime_type"}
        if order_by not in valid_cols:
            order_by = "id"

        sql = f"""
            SELECT id, timestamp, host, method, url, has_params, edited,
                   status_code, length, mime_type, extension,
                   COALESCE(color, '') as color, COALESCE(tags, '') as tags,
                   COALESCE(comment, '') as comment
            FROM requests
            {where}
            ORDER BY {order_by} {direction}
            LIMIT ? OFFSET ?
        """
        async with self._db.execute(sql, params + [limit, offset]) as cur:
            rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def get_full_entry(self, row_id: int) -> dict | None:
        """Load a full record including bodies."""
        assert self._db
        async with self._db.execute("SELECT * FROM requests WHERE id=?", (row_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None

        entry = dict(row)

        # Load bodies from disk if needed
        from pentool.storage.large_body_handler import LargeBodyHandler

        if entry.get("request_body_ref"):
            try:
                entry["request_body"] = LargeBodyHandler.load(entry["request_body_ref"]).decode(
                    "utf-8", errors="replace"
                )
            except (OSError, ValueError) as e:
                logger.warning("get_full_entry: failed to load req body ref=%s: %s", entry["request_body_ref"], e)
                entry["request_body"] = "(could not load body)"

        if entry.get("response_body_ref"):
            try:
                entry["response_body"] = LargeBodyHandler.load(entry["response_body_ref"]).decode(
                    "utf-8", errors="replace"
                )
            except (OSError, ValueError) as e:
                logger.warning("get_full_entry: failed to load resp body ref=%s: %s", entry["response_body_ref"], e)
                entry["response_body"] = "(could not load body)"

        # Deserialize JSON headers
        for key in ("request_headers", "response_headers"):
            raw = entry.get(key)
            if raw:
                try:
                    entry[key] = json.loads(raw)
                except (ValueError, TypeError) as e:
                    logger.warning("get_full_entry: bad JSON in %s (row_id=%s): %s", key, entry.get("id"), e)
                    entry[key] = {}
            else:
                entry[key] = {}

        return entry

    async def export_all_requests(self, limit: int = 10000) -> list[dict]:
        if not self._db:
            return []
        try:
            async with self._db.execute(
                """SELECT id, timestamp, method, url, request_headers,
                          request_body, request_body_ref,
                          response_headers, response_body, response_body_ref,
                          status_code
                   FROM requests
                   ORDER BY id DESC
                   LIMIT ?""",
                (limit,),
            ) as cur:
                rows = await cur.fetchall()
        except (OperationalError, ProgrammingError) as exc:
            logger.warning("export_all_requests: query failed: %s", exc)
            return []

        result = []
        from pentool.storage.large_body_handler import LargeBodyHandler

        # Convert sqlite3.Row → dict so that .get() works
        rows = [dict(r) for r in rows]
        # Batch-load all large bodies to avoid N+1 disk reads
        req_refs = [r.get("request_body_ref") for r in rows]
        resp_refs = [r.get("response_body_ref") for r in rows]
        all_refs = list(set(filter(None, req_refs + resp_refs)))
        loaded = LargeBodyHandler.load_batch(all_refs)
        for row in rows:
            entry = dict(row)
            # Load large bodies from batch cache
            ref = entry.get("request_body_ref")
            if ref and ref in loaded:
                entry["request_body"] = loaded[ref].decode("utf-8", errors="replace")
            elif entry.get("request_body_ref"):
                entry["request_body"] = ""
            ref = entry.get("response_body_ref")
            if ref and ref in loaded:
                entry["response_body"] = loaded[ref].decode("utf-8", errors="replace")
            elif entry.get("response_body_ref"):
                entry["response_body"] = ""
            # Deserialize headers
            import json as _json

            for key in ("request_headers", "response_headers"):
                raw = entry.get(key)
                if raw and isinstance(raw, str):
                    try:
                        entry[key] = _json.loads(raw)
                    except (ValueError, TypeError):
                        entry[key] = {}
                elif not raw:
                    entry[key] = {}
            result.append(entry)

        return result

    async def count(self, filters: FilterSpec | None = None) -> int:
        assert self._db
        where, params = self._build_where(filters)
        async with self._db.execute(f"SELECT COUNT(*) FROM requests {where}", params) as cur:
            row = await cur.fetchone()
        return row[0] if row else 0

    async def count_distinct_hosts(self) -> int:
        assert self._db
        async with self._db.execute("SELECT COUNT(DISTINCT host) FROM requests") as cur:
            row = await cur.fetchone()
        return row[0] if row else 0

    async def search(self, query: str, limit: int = 100) -> list[dict]:
        """Full-text search via FTS5."""
        assert self._db
        sql = """
            SELECT r.id, r.timestamp, r.host, r.method, r.url,
                   r.status_code, r.length, r.mime_type
            FROM requests r
            JOIN requests_fts f ON r.id = f.rowid
            WHERE requests_fts MATCH ?
            ORDER BY r.id DESC
            LIMIT ?
        """
        try:
            async with self._db.execute(sql, (query, limit)) as cur:
                rows = await cur.fetchall()
            return [dict(r) for r in rows]
        except (OperationalError, ProgrammingError) as e:
            logger.warning("search: FTS query failed for %r: %s", query, e)
            return []

    async def clear_all(self) -> None:
        """Delete all records and associated large body files from disk."""
        assert self._db
        from pentool.storage.large_body_handler import LargeBodyHandler

        # First collect all file refs
        async with self._db.execute(
            "SELECT request_body_ref, response_body_ref FROM requests"
            " WHERE request_body_ref IS NOT NULL OR response_body_ref IS NOT NULL"
        ) as cur:
            rows = await cur.fetchall()
        # Delete files
        for row in rows:
            if row["request_body_ref"]:
                try:
                    LargeBodyHandler.delete(row["request_body_ref"])
                except (OSError, ValueError) as e:
                    logger.warning("clear_all: failed to delete req body file %s: %s", row["request_body_ref"], e)
            if row["response_body_ref"]:
                try:
                    LargeBodyHandler.delete(row["response_body_ref"])
                except (OSError, ValueError) as e:
                    logger.warning("clear_all: failed to delete resp body file %s: %s", row["response_body_ref"], e)
        # Now delete records from DB
        await self._db.execute("DELETE FROM requests")
        await self._db.execute("DELETE FROM requests_fts")
        await self._db.commit()
        logger.info("HttpStorage: clear_all done, removed %d large body files", len(rows))

    async def get_request_by_id(self, request_id: int) -> dict | None:
        return await self.get_full_entry(request_id)

    async def update_comment(self, request_id: int, comment: str) -> None:
        """Update comment for a request."""
        assert self._db
        await self._db.execute("UPDATE requests SET comment = ? WHERE id = ?", (comment, request_id))
        await self._db.commit()

    async def get_comment(self, request_id: int) -> str:
        """Get comment for a request."""
        assert self._db
        async with self._db.execute("SELECT comment FROM requests WHERE id = ?", (request_id,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else ""

    async def update_tags(self, request_id: int, tags: str) -> None:
        """Update tags for a request (comma-separated)."""
        assert self._db
        await self._db.execute("UPDATE requests SET tags = ? WHERE id = ?", (tags, request_id))
        await self._db.commit()

    async def update_color(self, request_id: int, color: str) -> None:
        """Update color mark for a request."""
        assert self._db
        await self._db.execute("UPDATE requests SET color = ? WHERE id = ?", (color, request_id))
        await self._db.commit()

    async def get_tags(self, request_id: int) -> str:
        """Get tags for a request."""
        assert self._db
        async with self._db.execute("SELECT tags FROM requests WHERE id = ?", (request_id,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else ""

    # ── Unified interface alias ──────────────────────────────────────────────
    get_batch = get_metadata_batch

    def _build_where(self, filters: FilterSpec | None) -> tuple[str, list]:
        """Build a WHERE clause from a FilterSpec.

        Replaces the old dict-based build_where. Accepts FilterSpec or None.
        """
        if not filters or filters.is_empty:
            return "", []
        return filters.to_sql()
