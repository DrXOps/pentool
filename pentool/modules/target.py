"""Target / SiteMap — target tree from proxy traffic."""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from pentool.core.logging import get_logger
from pentool.storage.base_sqlite_storage import BaseSqliteStorage

if TYPE_CHECKING:
    from pentool.utils.parser import ParsedRequest

logger = get_logger(__name__)


@dataclass
class SiteNode:
    """Tree node: host + path."""

    host: str
    path: str  # "/" for root, "/api/users" for endpoint
    methods: set[str] = field(default_factory=set)
    request_count: int = 0
    last_seen: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    in_scope: bool = False
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    #: Who found this endpoint: "" — real traffic or the spider, "recon" — the AI
    #: discovery screen. Sticky: once recon claimed a path, later traffic does not
    #: erase the mark (the tree badges it either way).
    source: str = ""
    # ── Registry metadata: what a scan/prioritiser needs to know about a URL ──
    #: First time the URL was registered by any producer (proxy, Recon, crawler).
    first_seen: datetime | None = None
    #: Evidence of the last observed response (any producer that got one).
    last_status: int | None = None
    last_size: int | None = None
    content_type: str = ""
    #: Last time the crawler actually fetched the page (crawl cache / TTL).
    last_crawled_at: datetime | None = None
    #: An HTML form was seen on this page (an input surface, not another URL).
    has_form: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "host": self.host,
            "path": self.path,
            "methods": list(self.methods),
            "request_count": self.request_count,
            "last_seen": self.last_seen.isoformat(),
            "in_scope": self.in_scope,
            "source": self.source,
            "first_seen": self.first_seen.isoformat() if self.first_seen else "",
            "last_status": self.last_status,
            "last_size": self.last_size,
            "content_type": self.content_type,
            "last_crawled_at": self.last_crawled_at.isoformat() if self.last_crawled_at else "",
            "has_form": self.has_form,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SiteNode":
        ts = d.get("last_seen", "")
        try:
            ts = datetime.fromisoformat(ts)
        except (ValueError, TypeError):
            ts = datetime.now(timezone.utc)

        def _dt(value) -> datetime | None:  # noqa: ANN001
            if not value:
                return None
            try:
                return datetime.fromisoformat(str(value))
            except (ValueError, TypeError):
                return None

        return cls(
            id=d.get("id", str(uuid.uuid4())),
            host=d["host"],
            path=d["path"],
            methods=set(d.get("methods", [])),
            request_count=d.get("request_count", 0),
            last_seen=ts,
            in_scope=bool(d.get("in_scope", False)),
            source=str(d.get("source", "") or ""),
            first_seen=_dt(d.get("first_seen")) or ts,
            last_status=d.get("last_status"),
            last_size=d.get("last_size"),
            content_type=str(d.get("content_type") or ""),
            last_crawled_at=_dt(d.get("last_crawled_at")),
            has_form=bool(d.get("has_form", False)),
        )


class SiteMap(BaseSqliteStorage):
    """Target tree from proxy traffic (lazy persistent SQLite connection)."""

    def __init__(self, db_path: str) -> None:
        super().__init__(db_path=db_path)
        # host -> path -> SiteNode
        self._nodes: dict[str, dict[str, SiteNode]] = {}
        # Scope is tracked independently of _nodes (normalized, port-stripped
        # host names) so that adding a host to scope from Proxy works even
        # if Target hasn't seen any traffic for it yet (or saw it under a
        # host:port key that doesn't match the port-less host the user/Proxy
        # refers to). Previously set_in_scope() was a no-op unless the exact
        # host string already existed as a node — a host added to scope
        # before any matching traffic arrived (or under a different
        # host:port key) silently never got flagged, with no error raised.
        self._scope_hosts: set[str] = set()
        # Wildcard scope: list of suffixes like ".example.com" — any host
        # ending with one of these is considered in scope.
        self._scope_wildcards: list[str] = []
        #: Serialises the async save/load cycles of this map. Request handlers
        #: add nodes synchronously between the awaits of a write; the lock keeps
        #: two writers (or a read and a write) from interleaving the cycles.
        self._lock = asyncio.Lock()

    async def init_db(self, path: str) -> None:
        """Open/create the connection and ensure the `site_map` table exists."""
        # BaseSqliteStorage._connect() opens self._db and applies the shared
        # PRAGMAs (WAL/busy_timeout) common to every storage class. Schema is
        # applied on the SAME persistent connection (not a second get_db()),
        # reusing the shared DDL from core.db_schema so `site_map` and its
        # unique index stay defined in one place. All statements are
        # idempotent (CREATE TABLE/INDEX IF NOT EXISTS), so this is safe to
        # run against an already-initialized project DB.
        await self._connect(path)
        from pentool.core.db_schema import _SCHEMA

        await self._db.executescript(_SCHEMA)
        await self._db.commit()
        # Projects created before 2026-12-01 have no `source` column; CREATE TABLE IF
        # NOT EXISTS does not add columns to an existing table, so the upgrade is an
        # explicit ALTER. It runs once per project and is a no-op afterwards.
        try:
            await self._db.execute("ALTER TABLE site_map ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            await self._db.commit()
            logger.debug("target: site_map.source added to an older project database")
        except Exception as exc:  # noqa: BLE001 — expected after the first launch (duplicate column)
            # "duplicate column name" on every launch after the first — expected, hence
            # debug; anything else would be a broken schema and shows up on save/load.
            logger.debug("target: site_map.source already present: %s", exc)
        # Registry metadata (2026-12-17): what a scan/prioritiser needs to know about
        # a URL besides "it exists". Same explicit ALTER: the shared DDL creates the
        # table for new projects, these lines upgrade the older ones in place.
        for column, definition in (
            ("first_seen", "TEXT NOT NULL DEFAULT ''"),
            ("last_status", "INTEGER"),
            ("last_size", "INTEGER"),
            ("content_type", "TEXT NOT NULL DEFAULT ''"),
            ("last_crawled_at", "TEXT NOT NULL DEFAULT ''"),
            ("has_form", "INTEGER NOT NULL DEFAULT 0"),
        ):
            try:
                await self._db.execute(f"ALTER TABLE site_map ADD COLUMN {column} {definition}")
                await self._db.commit()
                logger.debug("target: site_map.%s added to an older project database", column)
            except Exception as exc:  # noqa: BLE001 — duplicate column is the expected case
                logger.debug("target: site_map.%s already present: %s", column, exc)

    @staticmethod
    def _norm_host(host: str) -> str:
        """Normalize a host for scope comparisons: lowercase, no port."""
        return host.split(":")[0].strip().lower()

    @staticmethod
    def _strip_default_port(host: str) -> str:
        """Return ``host`` with a DEFAULT http/https port stripped (host:443 → host).

        Non-standard ports (e.g. :8443) are kept — they are distinct endpoints.
        """
        try:
            if ":" in host:
                bare, _, port = host.rpartition(":")
                if port in ("80", "443"):
                    return bare
        except Exception:
            pass
        return host

    def add_request(self, req: "ParsedRequest", count: bool = True, source: str = "") -> None:
        """Add a discovered URL to the tree.

        Args:
            req: parsed request to register (host + path).
            count: when True (default), a re-addition of an existing path bumps
                its request_count by one. Pass count=False for "discovery" sources
                (spider crawl, AI-suggested endpoints) so re-crawling the same
                target does NOT inflate the node counter — that counter should
                track real HTTP requests, not how many times the crawler re-found
                an already-known page. Real proxy traffic always uses count=True.
            source: who found it — `"recon"` for the AI discovery screen, `""` for
                traffic and the spider. Sticky: a later visit does not clear the mark,
                because "recon found this endpoint" stays true.
        """
        try:
            parsed = urlparse(req.url)
            host = parsed.netloc or parsed.hostname or req.url
            path = parsed.path or "/"
            if not path:
                path = "/"
        except Exception:
            return

        now = datetime.now(timezone.utc)
        # Merge the browser-CONNECT host ("host:443") and a seed host ("host")
        # into ONE tree node, but only strip the DEFAULT ports (80/443) — a
        # non-standard port (e.g. :8443) is a genuinely separate endpoint and
        # must stay its own host.
        host_key = self._strip_default_port(host)
        host_map = self._nodes.setdefault(host_key, {})
        in_scope = self._norm_host(host_key) in self._scope_hosts

        if path in host_map:
            node = host_map[path]
            node.methods.add(req.method)
            if count:
                node.request_count += 1
            node.last_seen = now
            if source:
                node.source = source
        else:
            host_map[path] = SiteNode(
                host=host_key,
                path=path,
                methods={req.method},
                request_count=1,
                last_seen=now,
                in_scope=in_scope,
                source=source,
                first_seen=now,
            )

    def record_metadata(
        self,
        host: str,
        path: str,
        *,
        status: int | None = None,
        size: int | None = None,
        content_type: str = "",
        crawled: bool = False,
        has_form: bool = False,
    ) -> SiteNode | None:
        """Attach response/crawl evidence to an existing node (registry metadata).

        Used by Recon (verified endpoints), the crawler (crawled pages, forms) and
        the scanner (probe results). Returns the node, or None when the path is
        unknown (call add_request first — the registry is the single writer).
        """
        host_key = self._strip_default_port(host)
        node = self._nodes.get(host_key, {}).get(path)
        if node is None:
            return None
        if status is not None:
            node.last_status = int(status)
        if size is not None:
            node.last_size = int(size)
        if content_type:
            node.content_type = content_type
        if crawled:
            node.last_crawled_at = datetime.now(timezone.utc)
        if has_form:
            node.has_form = True
        return node

    def get_tree(self) -> dict[str, list[SiteNode]]:
        # Start with hosts that have real traffic (nodes registered via add_request).
        tree = {host: sorted(paths.values(), key=lambda n: n.path) for host, paths in self._nodes.items()}
        # Include scope-only hosts that have NO traffic node yet. set_in_scope()
        # tracks these in _scope_hosts independently of _nodes, but get_tree()
        # previously omitted them — so a host added to scope from the Proxy
        # history never appeared in the Target tree ("scope didn't sync").
        # Only emit a bare (empty) host when no existing node shares its
        # normalized host, so host:port nodes aren't duplicated.
        for host in self._scope_hosts:
            if any(self._norm_host(h) == host for h in self._nodes):
                continue
            if host not in tree:
                tree[host] = []
        return tree

    def get_hosts(self) -> list[str]:
        return sorted(self._nodes.keys())

    def get_paths(self, host: str) -> list[SiteNode]:
        return sorted(self._nodes.get(host, {}).values(), key=lambda n: n.path)

    def get_node(self, host: str, path: str) -> SiteNode | None:
        """One registered URL's node (with its registry metadata), or None."""
        return self._nodes.get(self._strip_default_port(host), {}).get(path)

    def get_scope(self) -> list[str]:
        # Union of hosts flagged via nodes (legacy/DB-loaded state) and hosts
        # registered in _scope_hosts before any matching node existed.
        node_hosts = {h for h, paths in self._nodes.items() if any(n.in_scope for n in paths.values())}
        explicit_hosts = {h for h in self._nodes if self._norm_host(h) in self._scope_hosts}
        return sorted(node_hosts | explicit_hosts)

    def get_scope_rules(self) -> list[str]:
        """Return all scope rules (exact hosts + wildcards) for display / editing."""
        return sorted(self._scope_hosts) + sorted(f"*{s}" for s in self._scope_wildcards)

    def get_request_count(self, host: str) -> int:
        return sum(n.request_count for n in self._nodes.get(host, {}).values())

    def set_in_scope(self, host: str, in_scope: bool) -> None:
        """Set scope status for host (tracked in _scope_hosts independently of _nodes).

        If host starts with ``*`` (e.g. ``*.example.com``), it's treated as a
        wildcard suffix — all matching hosts are in scope.
        """
        if host.startswith("*"):
            # Wildcard rule: store the suffix (without the leading *).
            suffix = host[1:]  # e.g. ".example.com"
            if in_scope:
                if suffix not in self._scope_wildcards:
                    self._scope_wildcards.append(suffix)
            else:
                self._scope_wildcards = [s for s in self._scope_wildcards if s != suffix]
            return
        norm = self._norm_host(host)
        if in_scope:
            self._scope_hosts.add(norm)
        else:
            self._scope_hosts.discard(norm)
        for h, paths in self._nodes.items():
            if self._norm_host(h) == norm:
                for node in paths.values():
                    node.in_scope = in_scope

    def is_in_scope(self, host: str) -> bool:
        norm = self._norm_host(host)
        if norm in self._scope_hosts:
            return True
        # Check wildcards: host ends with one of the wildcard suffixes.
        for suffix in self._scope_wildcards:
            if norm.endswith(suffix):
                return True
        paths = self._nodes.get(host, {})
        return any(n.in_scope for n in paths.values())

    async def save(self) -> None:
        try:
            if not await self.ensure_open():
                return
            # Snapshot the live map BEFORE the first await. Rows are written from
            # a stable copy: a request that arrives while the write is in flight
            # mutates the live dicts (it used to cross the loop's iteration and
            # raise "dictionary changed size during iteration") and stays in
            # memory for the next flush instead of being lost.
            rows = [
                (
                    node.id,
                    node.host,
                    node.path,
                    json.dumps(list(node.methods)),
                    node.request_count,
                    node.last_seen.isoformat(),
                    1 if node.in_scope else 0,
                    node.source,
                    node.first_seen.isoformat() if node.first_seen else "",
                    node.last_status,
                    node.last_size,
                    node.content_type or "",
                    node.last_crawled_at.isoformat() if node.last_crawled_at else "",
                    1 if node.has_form else 0,
                )
                for paths in self._nodes.values()
                for node in paths.values()
            ]
            wildcards_json = ",".join(self._scope_wildcards)
            async with self._lock:
                db = self._db
                for row in rows:
                    await db.execute(
                        """
                        INSERT INTO site_map
                            (id, host, path, methods, request_count, last_seen, in_scope, source,
                             first_seen, last_status, last_size, content_type, last_crawled_at, has_form)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(host, path) DO UPDATE SET
                            methods = excluded.methods,
                            request_count = excluded.request_count,
                            last_seen = excluded.last_seen,
                            in_scope = excluded.in_scope,
                            source = excluded.source,
                            first_seen = CASE WHEN excluded.first_seen != '' THEN excluded.first_seen
                                              ELSE site_map.first_seen END,
                            last_status = COALESCE(excluded.last_status, site_map.last_status),
                            last_size = COALESCE(excluded.last_size, site_map.last_size),
                            content_type = CASE WHEN excluded.content_type != '' THEN excluded.content_type
                                                ELSE site_map.content_type END,
                            last_crawled_at = CASE WHEN excluded.last_crawled_at != '' THEN excluded.last_crawled_at
                                                   ELSE site_map.last_crawled_at END,
                            has_form = MAX(excluded.has_form, site_map.has_form)
                        """,
                        row,
                    )
                # Save wildcard scope rules on the SAME persistent connection.
                # `db_schema.set_project_setting()` opens its own aiosqlite
                # connection to this file — that second connection competes for
                # the write lock with the transaction opened above and raised
                # "database is locked" (silently swallowed by the except below,
                # so nothing was saved at all). One connection, one commit.
                if self._db_path:
                    await db.execute(
                        "INSERT INTO project_settings (key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        ("scope_wildcards", wildcards_json),
                    )
                await db.commit()
        except Exception:
            # Site map not saved: on the next launch the project will open
            # without it. The traceback is mandatory — without it the cause can't be found.
            logger.error("SiteMap.save error", exc_info=True)

    async def load(self) -> None:
        try:
            if not await self.ensure_open():
                return
            async with self._lock:
                db = self._db
                async with db.execute("SELECT * FROM site_map") as cur:
                    rows = [dict(row) for row in await cur.fetchall()]
                raw_wildcards = ""
                if self._db_path:
                    async with db.execute(
                        "SELECT value FROM project_settings WHERE key = ?",
                        ("scope_wildcards",),
                    ) as cur:
                        wildrow = await cur.fetchone()
                    raw_wildcards = wildrow[0] if wildrow else ""
            # MERGE, never clear: Recon/proxy can add nodes while the read is in
            # flight (and before the first read finishes — the project may have
            # been collecting since it opened). A clear here dropped everything
            # added since the last flush; the read only fills in what memory
            # does not know yet.
            for data in rows:
                host = data["host"]
                path = data["path"]
                host_map = self._nodes.setdefault(host, {})
                db_methods = set(json.loads(data["methods"] or "[]"))
                db_in_scope = bool(data["in_scope"])
                db_source = str(data.get("source") or "")

                def _db_dt(key: str) -> datetime | None:
                    raw = data.get(key)
                    if not raw:
                        return None
                    try:
                        return datetime.fromisoformat(str(raw))
                    except (TypeError, ValueError):
                        return None

                db_first_seen = _db_dt("first_seen")
                db_crawled_at = _db_dt("last_crawled_at")
                db_last_status = data.get("last_status")
                db_last_size = data.get("last_size")
                db_content_type = str(data.get("content_type") or "")
                db_has_form = bool(data.get("has_form") or 0)

                existing = host_map.get(path)
                if existing is None:
                    node = SiteNode(
                        id=data["id"],
                        host=host,
                        path=path,
                        methods=db_methods,
                        request_count=data["request_count"],
                        last_seen=datetime.fromisoformat(data["last_seen"]),
                        in_scope=db_in_scope,
                        source=db_source,
                        first_seen=db_first_seen,
                        last_status=db_last_status,
                        last_size=db_last_size,
                        content_type=db_content_type,
                        last_crawled_at=db_crawled_at,
                        has_form=db_has_form,
                    )
                    host_map[path] = node
                else:
                    node = existing
                    node.methods.update(db_methods)
                    node.request_count = max(node.request_count, data["request_count"])
                    try:
                        seen = datetime.fromisoformat(data["last_seen"])
                    except (TypeError, ValueError):
                        seen = None
                    if seen is not None and seen > node.last_seen:
                        node.last_seen = seen
                    node.in_scope = node.in_scope or db_in_scope
                    if not node.source and db_source:
                        node.source = db_source
                    # Registry metadata: the live (newer) value wins, the DB fills
                    # in what memory has not observed yet.
                    if db_first_seen is not None and (node.first_seen is None or db_first_seen < node.first_seen):
                        node.first_seen = db_first_seen
                    if node.last_status is None:
                        node.last_status = db_last_status
                    if node.last_size is None:
                        node.last_size = db_last_size
                    if not node.content_type and db_content_type:
                        node.content_type = db_content_type
                    if db_crawled_at is not None and (
                        node.last_crawled_at is None or db_crawled_at > node.last_crawled_at
                    ):
                        node.last_crawled_at = db_crawled_at
                    node.has_form = node.has_form or db_has_form
                if node.first_seen is None:
                    node.first_seen = node.last_seen
                if node.in_scope:
                    self._scope_hosts.add(self._norm_host(host))
            # Wildcards: union of what the project stored and what memory already
            # knew, so a scope rule added since the last save survives the read.
            if raw_wildcards:
                for suffix in raw_wildcards.split(","):
                    suffix = suffix.strip()
                    if suffix and suffix not in self._scope_wildcards:
                        self._scope_wildcards.append(suffix)
        except Exception:
            # Site map not loaded: the Target screen will be empty even though
            # the data is in the DB. The traceback is mandatory.
            logger.error("SiteMap.load error", exc_info=True)

    def clear(self) -> None:
        self._nodes.clear()
        self._scope_hosts.clear()
        self._scope_wildcards.clear()

    def export_json(self) -> dict:
        return {host: [n.to_dict() for n in nodes] for host, nodes in self.get_tree().items()}

    def export_json_v2(self) -> dict:
        """Full export including wildcard scope rules."""
        data = self.export_json()
        data["_scope_wildcards"] = self._scope_wildcards
        return data
