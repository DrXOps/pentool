"""TargetAPI — public Target/SiteMap interface for TUI and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from pentool.core.logging import get_logger
from pentool.modules.target import SiteMap, SiteNode

if TYPE_CHECKING:
    from pentool.utils.parser import ParsedRequest

from pentool.api.base_api import ExportableAPI

logger = get_logger(__name__)

__all__ = ["TargetAPI", "SiteNode", "SiteMap"]


class TargetAPI(ExportableAPI):
    def __init__(self, db_path: str = "") -> None:
        self._db_path = db_path
        self._sitemap = SiteMap(db_path=db_path)
        #: True once `load()` has read this project's map. The shared instance
        #: is the live map: reloading from the DB would drop nodes added since
        #: the last flush (Recon/proxy write straight into memory).
        self._loaded_from_db = False

    @property
    def is_loaded(self) -> bool:
        """The site map of this project has been read (or started empty)."""
        return self._loaded_from_db

    @property
    def sitemap(self) -> SiteMap:
        """Direct access to the SiteMap object."""
        return self._sitemap

    async def load(self) -> None:
        await self._sitemap.load()
        self._loaded_from_db = True

    async def save(self) -> None:
        await self._sitemap.save()

    async def close(self) -> None:
        """Close the persistent SiteMap SQLite connection (on quit / project switch)."""
        await self._sitemap.close()

    def add_request(self, req: "ParsedRequest", count: bool = True, source: str = "") -> None:
        """Register a URL in the tree; `source="recon"` marks an AI-discovered endpoint."""
        self._sitemap.add_request(req, count=count, source=source)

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
    ):
        """Attach response/crawl evidence to a registered URL (see SiteMap)."""
        return self._sitemap.record_metadata(
            host,
            path,
            status=status,
            size=size,
            content_type=content_type,
            crawled=crawled,
            has_form=has_form,
        )

    def get_node(self, host: str, path: str):
        """The registry metadata of one URL, or None."""
        return self._sitemap.get_node(host, path)

    def get_tree(self) -> dict[str, list[SiteNode]]:
        return self._sitemap.get_tree()

    def get_hosts(self) -> list[str]:
        return self._sitemap.get_hosts()

    def get_paths(self, host: str) -> list[SiteNode]:
        return self._sitemap.get_paths(host)

    def set_in_scope(self, host: str, in_scope: bool) -> None:
        """Set the scope flag for a host.

        Args:
            host: Host name.
            in_scope: True — host is in scope, False — out of scope.
        """
        self._sitemap.set_in_scope(host, in_scope)

    def get_scope(self) -> list[str]:
        return self._sitemap.get_scope()

    def get_scope_rules(self) -> list[str]:
        """Return all scope rules (exact hosts + wildcards) for display / editing."""
        return self._sitemap.get_scope_rules()

    def set_scope_wildcards(self, wildcards: list[str]) -> None:
        self._sitemap._scope_wildcards = list(wildcards)

    def clear(self) -> None:
        self._sitemap.clear()

    def export_json(self, path: str) -> None:
        data = self._sitemap.export_json()
        Path(path).write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
        logger.info("SiteMap exported to %s", path)

    # ── Project persistence ────────────────────────────────────────────────────

    def export_project_data(self) -> dict:
        return {"sitemap": self._sitemap.export_json_v2()}

    def import_project_data(self, data: dict) -> int:
        from pentool.modules.target import SiteNode

        sitemap_data = data.get("sitemap", {})
        self._sitemap.clear()
        loaded = 0
        # Restore wildcards if present
        wildcards = sitemap_data.get("_scope_wildcards", []) if isinstance(sitemap_data, dict) else []
        if wildcards:
            self._sitemap._scope_wildcards = list(wildcards)
        # Strip metadata keys for node iteration
        if isinstance(sitemap_data, dict):
            node_data = {k: v for k, v in sitemap_data.items() if not k.startswith("_")}
        else:
            node_data = sitemap_data
        for host, nodes in node_data.items():
            for node_dict in nodes:
                try:
                    node = SiteNode.from_dict(node_dict)
                    self._sitemap._nodes.setdefault(host, {})[node.path] = node
                    if node.in_scope:
                        self._sitemap._scope_hosts.add(self._sitemap._norm_host(host))
                    loaded += 1
                except Exception:
                    logger.warning("TargetAPI.import_project_data: skip node", exc_info=True)
        return loaded
