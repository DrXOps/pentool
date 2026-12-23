"""ProxyService — orchestrates ProxyServer + HttpStorage → EventBus."""

from __future__ import annotations

import asyncio
from typing import Callable

from pentool.api.proxy_api import InterceptedRequest, ProxyAPI
from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.core.event_bus import EventBus
from pentool.core.logging import get_logger
from pentool.services.base_service import BaseService
from pentool.storage.http_storage import HttpStorage

logger = get_logger(__name__)


class ProxyService(BaseService):
    def __init__(
        self,
        proxy_api: ProxyAPI,
        db_path: str,
        event_bus: EventBus | None = None,
        tui_loop: asyncio.AbstractEventLoop | None = None,
        on_log: Callable[[str], None] | None = None,
        on_storage_error: Callable[[str], None] | None = None,
        storage: HttpStorage | None = None,
    ) -> None:
        super().__init__(event_bus=event_bus, tui_loop=tui_loop, on_log=on_log)
        self._proxy_api = proxy_api
        self._db_path = db_path
        # DIP — accept an injected HttpStorage (e.g. a test double) instead
        # of always constructing a real one internally. Optional with a
        # factory default, matching the pattern already used for
        # ScannerAPI(http_client=None)/IntruderAPI(http_client=None) — see
        # (scanner refactor plan) section 2.2.
        self._storage = storage if storage is not None else HttpStorage()
        self._storage_ready = False
        self._pre_storage_queue: list[InterceptedRequest] = []
        self._pre_storage_queue_max = 2000
        # Optional callback(message: str) — fired when the DB file can't be
        # opened (e.g. "database is locked" because another Pentool
        # instance/process already has it open, or the path is unwritable).
        # Without this, such failures were logged only — requests silently
        # stopped being saved with zero indication in the UI of why.
        self._on_storage_error = on_storage_error

    def _report_storage_error(self, context: str, exc: Exception) -> None:
        msg = str(exc) or type(exc).__name__
        if self._on_storage_error:
            try:
                self._on_storage_error(f"{context}: {msg}")
            except Exception:
                logger.debug("ProxyService: storage-error callback failed", exc_info=True)

    async def init_storage(self) -> None:
        try:
            await self._storage.init_db(self._db_path)
            self._storage_ready = True
            logger.info("ProxyService: storage ready at %s", self._db_path)

            # Process requests that arrived before storage was ready
            if self._pre_storage_queue:
                logger.info("ProxyService: flushing %d pre-storage requests", len(self._pre_storage_queue))
                for queued_req in self._pre_storage_queue:
                    await self.store_request(queued_req)
                self._pre_storage_queue.clear()
        except Exception as exc:
            logger.error("ProxyService: storage init failed: %s", exc, exc_info=True)
            self._report_storage_error("Failed to open project database", exc)

    async def store_request(self, req: InterceptedRequest) -> int | None:
        if not self._storage_ready:
            # Bound the pre-storage queue — if DB init hangs/never completes,
            # this list must not grow unbounded (memory leak).
            if len(self._pre_storage_queue) >= self._pre_storage_queue_max:
                dropped = self._pre_storage_queue.pop(0)
                logger.error(
                    "ProxyService: pre_storage_queue full (%d), dropping oldest queued request id=%s to bound memory",
                    self._pre_storage_queue_max,
                    getattr(dropped, "id", "?"),
                )
            self._pre_storage_queue.append(req)
            return None

        try:
            parsed = req.to_parsed_request()
            row_id = await self._storage.add_request(
                parsed,
                req.response,
                is_websocket=req.is_websocket,
            )
            logger.debug("ProxyService: store_request saved row_id=%d req.id=%s", row_id, req.id)
            return row_id
        except Exception as exc:
            # This used to be a silent "logger.warning" — from the user's
            # perspective the request simply vanished from HTTP History with
            # no trace. Log at error level (with traceback) and retry once,
            # since most failures here are transient (e.g. DB busy/locked).
            logger.error(
                "ProxyService: store_request failed for req.id=%s, retrying once: %s",
                req.id,
                exc,
                exc_info=True,
            )
            try:
                parsed = req.to_parsed_request()
                row_id = await self._storage.add_request(
                    parsed,
                    req.response,
                    is_websocket=req.is_websocket,
                )
                logger.info("ProxyService: store_request retry succeeded, row_id=%d req.id=%s", row_id, req.id)
                return row_id
            except Exception as exc2:
                logger.error(
                    "ProxyService: store_request retry failed for req.id=%s — request LOST from history: %s",
                    req.id,
                    exc2,
                    exc_info=True,
                )
                return None

    def _effective_filters(self, spec: FilterSpec | None) -> FilterSpec:
        """Resolve scope_only/is_websocket defaults.

        - scope_only → expands to concrete host list from proxy scope
        - adds is_websocket=False if not set (HTTP history default)
        - adds scope_only predicate consumed here (not passed to storage)
        """
        predicates: list[FilterPredicate] = []
        has_scope = False
        is_ws: bool | None = None

        if spec:
            for p in spec.predicates:
                if p.field == "scope_only" and p.operator == FilterOp.EQ and p.value is True:
                    has_scope = True
                elif p.field == "is_websocket":
                    is_ws = p.value
                else:
                    predicates.append(p)

        # Default: HTTP history = non-WS
        if is_ws is None:
            predicates.append(FilterPredicate("is_websocket", FilterOp.EQ, False))
        else:
            predicates.append(FilterPredicate("is_websocket", FilterOp.EQ, is_ws))

        # Expand scope_only → concrete host list
        if has_scope:
            proxy = self._proxy_api.get_proxy()
            scope_hosts = proxy.scope if proxy else []
            if scope_hosts:
                predicates.append(FilterPredicate("hosts", FilterOp.IN, scope_hosts))

        return FilterSpec(predicates=predicates)

    async def get_history(
        self,
        offset: int = 0,
        limit: int = 1000,
        filters: FilterSpec | None = None,
        order_by: str | None = None,
        desc: bool = True,
    ) -> list[dict]:
        if not self._storage_ready:
            return []

        try:
            effective = self._effective_filters(filters)
            rows = await self._storage.get_metadata_batch(
                offset=offset,
                limit=limit,
                filters=effective if not effective.is_empty else None,
                order_by=order_by or "id",
                desc=desc,
            )
            return rows
        except Exception as exc:
            logger.warning("ProxyService: get_history failed: %s", exc, exc_info=True)
            return []

    async def count_history(self, filters: FilterSpec | None = None) -> int:
        """Total rows matching filters."""
        if not self._storage_ready:
            return 0
        try:
            effective = self._effective_filters(filters)
            return await self._storage.count(effective if not effective.is_empty else None)
        except Exception as exc:
            logger.warning("ProxyService: count_history failed: %s", exc, exc_info=True)
            return 0

    async def get_request_by_id(self, request_id: int) -> dict | None:
        if not self._storage_ready:
            return None

        try:
            return await self._storage.get_request_by_id(request_id)
        except Exception as exc:
            logger.warning("ProxyService: get_request_by_id(%d) failed: %s", request_id, exc, exc_info=True)
            return None

    async def get_full_entry(self, row_id: int) -> dict | None:
        if not self._storage_ready:
            return None

        try:
            return await self._storage.get_full_entry(row_id)
        except Exception as exc:
            logger.warning("ProxyService: get_full_entry(%d) failed: %s", row_id, exc, exc_info=True)
            return None

    async def delete_request(self, row_id: int) -> None:
        if not self._storage_ready:
            return

        try:
            await self._storage.delete(row_id)
            logger.info("ProxyService: deleted request %d", row_id)
        except Exception as exc:
            logger.warning("ProxyService: delete_request(%d) failed: %s", row_id, exc, exc_info=True)

    async def update_response(self, row_id: int, response: object) -> None:
        if not self._storage_ready:
            return

        try:
            await self._storage.update_response(row_id, response)
            logger.debug("ProxyService: updated response for %d", row_id)
        except Exception as exc:
            logger.warning("ProxyService: update_response(%d) failed: %s", row_id, exc, exc_info=True)

    async def update_request(self, row_id: int, req: object) -> None:
        """Persist edited request fields of a history row; best-effort, never raises."""
        if not self._storage_ready:
            return

        try:
            await self._storage.update_request(row_id, req)
            logger.debug("ProxyService: updated request %d", row_id)
        except Exception:
            logger.error("ProxyService: update_request(%d) failed", row_id, exc_info=True)

    async def switch_db(self, new_db_path: str) -> None:
        try:
            logger.info("ProxyService: switch_db called for %s", new_db_path)
            await self._storage.switch_db(new_db_path)
            self._db_path = new_db_path
            self._storage_ready = True
            logger.info("ProxyService: switched to %s, storage_ready=%s", new_db_path, self._storage_ready)
        except Exception as exc:
            logger.error("ProxyService: switch_db failed", exc_info=True)
            self._storage_ready = False
            self._report_storage_error(f"Failed to open project database ({new_db_path})", exc)

    async def update_color(self, request_id: int, color: str) -> None:
        """Set color mark (public wrapper, avoids layer violation)."""
        if not self._storage_ready:
            return
        try:
            await self._storage.update_color(request_id, color)
        except Exception as exc:
            logger.warning("ProxyService: update_color(%d) failed: %s", request_id, exc, exc_info=True)

    async def update_tags(self, request_id: int, tags: str) -> None:
        """Set the tags for a request (comma-separated)."""
        if not self._storage_ready:
            return
        try:
            await self._storage.update_tags(request_id, tags)
        except Exception as exc:
            logger.warning("ProxyService: update_tags(%d) failed: %s", request_id, exc, exc_info=True)

    async def update_comment(self, request_id: int, comment: str) -> None:
        """Set the comment for a request."""
        if not self._storage_ready:
            return
        try:
            await self._storage.update_comment(request_id, comment)
        except Exception as exc:
            logger.warning("ProxyService: update_comment(%d) failed: %s", request_id, exc, exc_info=True)

    async def clear_history(self) -> None:
        if not self._storage_ready:
            return

        try:
            await self._storage.clear_all()
            logger.info("ProxyService: history cleared")
        except Exception as exc:
            logger.warning("ProxyService: clear_history failed: %s", exc, exc_info=True)

    def is_storage_ready(self) -> bool:
        return self._storage_ready

    async def close(self) -> None:
        """Close the underlying HTTP-history storage connection.

        Public wrapper — before this, app.py reached past ProxyService into
        its private `_storage` to close it on shutdown (a layer violation,
        see (scanner refactor plan) section 2.7).
        """
        try:
            await self._storage.close()
            self._storage_ready = False
        except Exception as exc:
            logger.warning("ProxyService: close failed: %s", exc, exc_info=True)

    async def export_all_requests(self, limit: int = 10000) -> list[dict]:
        """Export the full HTTP history for project save.

        Public wrapper — before this, project_manager.py read the private
        `_storage` directly to export history (a layer violation, see
        (scanner refactor plan) section 2.7).
        """
        if not self._storage_ready:
            return []
        try:
            return await self._storage.export_all_requests(limit=limit)
        except Exception:
            # History not exported — the export returns an empty list, which would
            # look like "no history". The traceback tells the two apart.
            logger.warning("ProxyService: export_all_requests failed", exc_info=True)
            return []

    async def reload_from_proxy(self, proxy_api: "ProxyAPI") -> None:
        """Synchronize storage from the in-memory proxy (for history clear/reset scenarios)."""
        if not self._storage_ready:
            return
        proxy = proxy_api.get_proxy() if proxy_api else None
        await self._storage.clear_all()
        if proxy is not None:
            for req in proxy.get_requests(limit=100_000):
                parsed = req.to_parsed_request()
                await self._storage.add_request(
                    parsed,
                    req.response,
                    is_websocket=getattr(req, "is_websocket", False),
                )

    # _emit and _log inherited from BaseService
