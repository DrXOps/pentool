"""Public API of the proxy module for TUI and CLI."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from pentool.api.base_api import ExportableAPI
from pentool.core.logging import get_logger
from pentool.utils.intercepted_request import InterceptedRequest

if TYPE_CHECKING:
    from pentool.modules.proxy import MatchReplaceRule, ProxyServer

logger = get_logger(__name__)

# Re-export types — TUI imports them from here, not from modules.proxy
__all__ = ["ProxyAPI", "InterceptedRequest", "MatchReplaceRule", "ProxyServer"]

# The proxy the TUI talks to is either an in-process ProxyServer (memory
# engine) or a ProxyClient facade over the isolated daemon (daemon engine).
# Annotation-only, hence the TYPE_CHECKING import above: `pentool.modules.proxy`
# imports aiohttp and `pentool.utils.cert` (cryptography), and with the default
# daemon engine neither is needed in this process at all. Importing them here
# put both on the launch path for every start.
ProxyLike = Any

#: Names that live in `pentool.modules.proxy` and are resolved on first use.
_LAZY_EXPORTS: dict[str, str] = {
    "MatchReplaceRule": "pentool.modules.proxy",
    "ProxyServer": "pentool.modules.proxy",
}


def __getattr__(name: str) -> Any:
    """Resolve the in-process proxy types only when someone asks for them."""
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def _lazy(name: str) -> Any:
    """One of `_LAZY_EXPORTS`, for use *inside* this module.

    A module-level `__getattr__` answers attribute access on the module object —
    it is not consulted for plain name lookup inside the module's own functions,
    so `isinstance(x, ProxyServer)` here would raise `NameError`. Going through
    `globals()` also keeps the names patchable, which is how the existing tests
    substitute a fake proxy server.
    """
    value = globals().get(name)
    return __getattr__(name) if value is None else value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})


class ProxyAPI(ExportableAPI):
    def __init__(self) -> None:
        self._proxy: ProxyLike = None

    def set_proxy(self, proxy: ProxyLike) -> None:
        logger.debug("ProxyAPI: set_proxy called, proxy=%s", proxy)
        self._proxy = proxy

    def get_proxy(self):
        return self._proxy

    @property
    def proxy(self):
        """Direct access to the proxy backend through the API layer.

        Used where direct server access is needed
        (proxy/screen.py for intercept, repeater/screen.py for scope).
        """
        return self._proxy

    def create_proxy(
        self,
        host: str = "127.0.0.1",
        port: int = 8080,
        cert_dir: str = "/tmp/pentool_certs",
        db_path: str | None = None,
    ) -> ProxyServer:
        # Memory engine only — the daemon engine never constructs ProxyServer
        # in this process (see the `_LAZY_EXPORTS` note above).
        proxy_class = _lazy("ProxyServer")
        proxy = proxy_class(host=host, port=port, cert_dir=cert_dir, db_path=db_path)
        self._proxy = proxy
        return proxy

    def is_running(self) -> bool:
        return bool(self._proxy and self._proxy.is_running)

    def get_port(self) -> int:
        if self._proxy:
            return self._proxy.port
        return 8080

    def get_host(self) -> str:
        if self._proxy:
            return self._proxy.host
        return "127.0.0.1"

    def get_status(self) -> dict:
        if self._proxy is None:
            return {
                "running": False,
                "host": "127.0.0.1",
                "port": 8080,
                "intercept_enabled": False,
                "scope": [],
                "rules_count": 0,
                "requests_count": 0,
                "waiting_count": 0,
            }
        return self._proxy.get_status()

    def get_requests(
        self,
        limit: int = 100,
        method: str | None = None,
        host: str | None = None,
    ) -> list[InterceptedRequest]:
        if self._proxy is None:
            return []
        return self._proxy.get_requests(limit=limit, method=method, host=host)

    def find_request(self, req_id: str) -> InterceptedRequest | None:
        """Find a request by ID.

        Args:
            req_id: Request UUID (full or partial).

        Returns:
            InterceptedRequest or None.
        """
        if self._proxy is None:
            return None
        # In-memory ProxyServer keeps its own _find_request; the daemon-backed
        # ProxyClient resolves it over IPC. Duck-typed on purpose: asking for the
        # class would import `modules.proxy` (aiohttp + `pentool.utils.cert`) into
        # a process that runs the daemon engine and never needs either.
        find = getattr(self._proxy, "_find_request", None) or self._proxy.find_request
        return find(req_id)

    def clear_requests(self) -> None:
        if self._proxy:
            self._proxy.clear_requests()

    def forward(self, req_id: str, modified_raw: str | None = None) -> None:
        """Forward a waiting request to the target server.

        Args:
            req_id: ID of the intercepted request.
            modified_raw: Modified raw HTTP text (optional).

        Returns:
            None

        Raises:
            RuntimeError: If the proxy is not initialized.
        """
        if self._proxy is None:
            raise RuntimeError("ProxyAPI: proxy not initialized")
        logger.debug("ProxyAPI: forward req_id=%s, has_modified=%s", req_id, bool(modified_raw))
        self._proxy.forward(req_id, modified_raw)

    def drop(self, req_id: str) -> None:
        """Drop a waiting request (return 502 to the browser).

        Args:
            req_id: ID of the intercepted request.

        Returns:
            None

        Raises:
            RuntimeError: If the proxy is not initialized.
        """
        if self._proxy is None:
            raise RuntimeError("ProxyAPI: proxy not initialized")
        logger.debug("ProxyAPI: drop req_id=%s", req_id)
        self._proxy.drop(req_id)

    def set_intercept(self, enabled: bool) -> None:
        if self._proxy:
            # ProxyServer.set_intercept() uses call_soon_threadsafe —
            # required for safely changing the flag from the TUI thread
            # while the proxy loop runs in its own asyncio thread.
            self._proxy.set_intercept(enabled)

    def get_intercept(self) -> bool:
        return bool(self._proxy and self._proxy.intercept_enabled)

    def set_scope(self, hosts: list[str]) -> None:
        if self._proxy:
            self._proxy.set_scope(hosts)

    def get_scope(self) -> list[str]:
        if self._proxy:
            return list(self._proxy.scope)
        return []

    def get_match_replace_rules(self) -> list[MatchReplaceRule]:
        if self._proxy:
            return list(self._proxy.match_replace_rules)
        return []

    def set_match_replace_rules(self, rules: list[MatchReplaceRule]) -> None:
        """Replace all match/replace rules.

        Args:
            rules: New list of MatchReplaceRule objects.

        Returns:
            None
        """
        if self._proxy:
            self._proxy.match_replace_rules = rules

    def export_project_data(self) -> dict:
        if self._proxy is None:
            return {"proxy": {"scope": [], "match_replace": []}, "http_history": []}

        return {
            "proxy": {
                "scope": list(self._proxy.scope),
                "match_replace": [r.to_dict() for r in self._proxy.match_replace_rules],
            },
            "http_history": [r.to_dict() for r in self._proxy.get_requests(limit=10000)],
        }

    def import_project_data(self, data: dict) -> tuple[int, str]:
        if self._proxy is None:
            return 0, "Proxy not initialized"

        # Scope
        self._proxy.scope = data.get("proxy", {}).get("scope", [])

        # Match/Replace
        mr_data = data.get("proxy", {}).get("match_replace", [])
        rule_class = _lazy("MatchReplaceRule")

        self._proxy.match_replace_rules = [rule_class.from_dict(r) for r in mr_data]

        # HTTP History
        loaded_requests: list[InterceptedRequest] = []
        loaded = 0
        for req_data in data.get("http_history", []):
            try:
                req = InterceptedRequest.from_dict(req_data)
                loaded_requests.append(req)
                loaded += 1
            except Exception:
                logger.warning("import_project_data: failed to restore request", exc_info=True)
        self._proxy.replace_requests(loaded_requests)

        return loaded, ""
