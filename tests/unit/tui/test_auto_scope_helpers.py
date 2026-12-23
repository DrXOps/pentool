"""Unit tests: tui/mixins/auto_scope.py — host extraction, scope sync, tech detect.

All collaborators (TargetScreen's sitemap, ProxyClient, TechDetector services,
Lightpanda, event bus, app.run_worker) are replaced by small recording doubles:
no Textual app, no network, no real fingerprint run.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from pentool.tui.mixins import auto_scope as auto_scope_module
from pentool.tui.mixins.auto_scope import (
    TECH_DETECT_WORKER_GROUP,
    _extract_host,
    _force_scope_host,
    _get_proxy,
    _get_sitemap,
    _maybe_auto_scope_host,
    _maybe_auto_scope_request,
    _spawn_tech_detect,
    _strip_default_port,
    _tech_detect_and_cache,
    _update_target_tree_tech,
)


class _Sitemap:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[tuple[str, bool]] = []

    def set_in_scope(self, host: str, value: bool) -> None:
        if self.error is not None:
            raise self.error
        self.calls.append((host, value))


class _Proxy:
    def __init__(self, scope: list[str] | None = None, *, error: Exception | None = None) -> None:
        self.scope = list(scope or [])
        self.error = error
        self.set_scope_calls: list[list[str]] = []

    def set_scope(self, scope: list[str]) -> None:
        if self.error is not None:
            raise self.error
        self.set_scope_calls.append(list(scope))
        self.scope = list(scope)


class _App:
    """Recording app double: target screen + proxy + worker launch."""

    def __init__(
        self,
        *,
        sitemap: _Sitemap | None = None,
        api_missing: bool = False,
        require_error: Exception | None = None,
        proxy: _Proxy | None = None,
        proxy_property_error: Exception | None = None,
        worker_error: Exception | None = None,
        target_screen: object | None = None,
        screen_error: Exception | None = None,
    ) -> None:
        self.sitemap = sitemap
        self.api_missing = api_missing
        self.require_error = require_error
        self._proxy = proxy
        self._proxy_property_error = proxy_property_error
        self.worker_error = worker_error
        self.worker_calls: list[tuple[object, dict]] = []
        self.target_screen = target_screen
        self.screen_error = screen_error

    def require_module_screen(self, module_id: str, cls: object) -> object:
        if self.require_error is not None:
            raise self.require_error
        api = None if self.api_missing else SimpleNamespace(sitemap=self.sitemap)
        return SimpleNamespace(_get_api=lambda: api)

    def run_worker(self, coro: object, **kwargs: object) -> None:
        if self.worker_error is not None:
            coro.close()
            raise self.worker_error
        self.worker_calls.append((coro, kwargs))

    def module_screen(self, module_id: str) -> object | None:
        if self.screen_error is not None:
            raise self.screen_error
        return self.target_screen


class _RaisingProxyApp(_App):
    @property
    def _proxy(self):  # type: ignore[override]
        raise RuntimeError("proxy unavailable")

    @_proxy.setter
    def _proxy(self, value: object) -> None:
        pass


class TestExtractHost:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("GET http://example.com/path HTTP/1.1\r\nHost: example.com\r\n\r\n", "example.com"),
            ("GET https://api.example.com:8443/x HTTP/1.1\r\n\r\n", "api.example.com:8443"),
            ("POST /login HTTP/1.1\r\nHost: shop.example.com\r\n\r\n", "shop.example.com"),
            ("POST /login HTTP/1.1\r\nhost: small.example.com:8080\r\n\r\n", "small.example.com:8080"),
            ("https://plain.example.com/page", "plain.example.com"),
            ("  http://trimmed.example.com/  ", "trimmed.example.com"),
            ("GET /only-path HTTP/1.1\r\nUser-Agent: test\r\n\r\n", None),
            ("not a request at all", None),
            ("", None),
        ],
    )
    def test_extract_host(self, raw: str, expected: str | None) -> None:
        assert _extract_host(raw) == expected

    def test_extract_host_request_line_without_url_or_host_header(self) -> None:
        assert _extract_host("DELETE /x HTTP/1.1\r\nAccept: */*\r\n") is None


class TestStripDefaultPort:
    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("example.com:80", "example.com"),
            ("example.com:443", "example.com"),
            ("example.com:8080", "example.com:8080"),
            ("example.com", "example.com"),
            ("[::1]:443", "[::1]"),
        ],
    )
    def test_strip_default_port(self, host: str, expected: str) -> None:
        assert _strip_default_port(host) == expected


class TestAppAccessors:
    def test_get_proxy_returns_app_proxy(self) -> None:
        proxy = _Proxy()
        assert _get_proxy(_App(proxy=proxy)) is proxy

    def test_get_proxy_false_when_property_raises(self) -> None:
        assert _get_proxy(_RaisingProxyApp()) is None

    def test_get_sitemap_returns_sitemap_via_target_screen(self) -> None:
        sitemap = _Sitemap()
        assert _get_sitemap(_App(sitemap=sitemap)) is sitemap

    def test_get_sitemap_none_when_api_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)
        assert _get_sitemap(_App(api_missing=True)) is None
        assert "TargetAPI is None" in log.warning.call_args.args[0]

    def test_get_sitemap_none_when_target_screen_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)
        assert _get_sitemap(_App(require_error=RuntimeError("not mounted"))) is None
        assert "query_one failed" in log.warning.call_args.args[0]


class TestSpawnTechDetect:
    def test_spawn_tech_detect_uses_worker_group(self) -> None:
        app = _App()

        _spawn_tech_detect("example.com", app)

        assert len(app.worker_calls) == 1
        coro, kwargs = app.worker_calls[0]
        assert kwargs == {
            "group": TECH_DETECT_WORKER_GROUP,
            "exclusive": False,
            "exit_on_error": False,
        }
        coro.close()

    def test_spawn_tech_detect_logs_spawn_errors(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)
        app = _App(worker_error=RuntimeError("app closing"))

        _spawn_tech_detect("example.com", app)

        log.exception.assert_called_once()
        assert "worker spawn failed" in log.exception.call_args.args[0]


class TestForceScopeHost:
    def test_empty_host_is_noop(self) -> None:
        sitemap = _Sitemap()
        app = _App(sitemap=sitemap, proxy=_Proxy(scope=["other.com"]))

        _force_scope_host("", app)

        assert sitemap.calls == []
        assert app.worker_calls == []

    def test_adds_host_to_sitemap_proxy_scope_and_spawns_detect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sitemap = _Sitemap()
        proxy = _Proxy(scope=["other.com"])
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com:443", app)

        assert sitemap.calls == [("example.com", True)]
        assert proxy.set_scope_calls == [["other.com", "example.com"]]
        spawn.assert_called_once_with("example.com", app)

    def test_host_already_in_proxy_scope_is_not_duplicated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sitemap = _Sitemap()
        proxy = _Proxy(scope=["example.com"])
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com", app)

        assert sitemap.calls == [("example.com", True)]
        assert proxy.set_scope_calls == []
        spawn.assert_called_once_with("example.com", app)

    def test_missing_sitemap_skips_detect_but_still_syncs_proxy(self, monkeypatch: pytest.MonkeyPatch) -> None:
        proxy = _Proxy(scope=[])
        app = _App(require_error=RuntimeError("no target screen"), proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com", app)

        assert proxy.set_scope_calls == [["example.com"]]
        spawn.assert_not_called()

    def test_sitemap_error_is_swallowed_and_proxy_still_synced(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sitemap = _Sitemap(error=RuntimeError("sitemap locked"))
        proxy = _Proxy(scope=[])
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com", app)

        assert proxy.set_scope_calls == [["example.com"]]
        spawn.assert_not_called()

    def test_missing_proxy_still_spawns_detect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sitemap = _Sitemap()
        app = _App(sitemap=sitemap, proxy=None)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com", app)

        assert sitemap.calls == [("example.com", True)]
        spawn.assert_called_once_with("example.com", app)

    def test_proxy_set_scope_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sitemap = _Sitemap()
        proxy = _Proxy(error=RuntimeError("proxy closed"))
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _force_scope_host("example.com", app)

        assert proxy.set_scope_calls == []
        spawn.assert_called_once_with("example.com", app)


class TestMaybeAutoScope:
    def test_empty_host_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cfg = MagicMock()
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: cfg)
        app = _App(sitemap=_Sitemap())

        _maybe_auto_scope_host("", app)

        assert app.worker_calls == []

    def test_disabled_in_config_does_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=False))
        sitemap = _Sitemap()
        proxy = _Proxy(scope=[])
        app = _App(sitemap=sitemap, proxy=proxy)

        _maybe_auto_scope_host("example.com", app)

        assert sitemap.calls == []
        assert proxy.set_scope_calls == []
        assert app.worker_calls == []

    def test_enabled_adds_scope_syncs_proxy_and_spawns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=True))
        sitemap = _Sitemap()
        proxy = _Proxy(scope=[])
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _maybe_auto_scope_host("example.com:80", app)

        assert sitemap.calls == [("example.com", True)]
        assert proxy.set_scope_calls == [["example.com"]]
        spawn.assert_called_once_with("example.com", app)

    def test_sitemap_error_stops_before_proxy_sync(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=True))
        sitemap = _Sitemap(error=RuntimeError("locked"))
        proxy = _Proxy(scope=[])
        app = _App(sitemap=sitemap, proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _maybe_auto_scope_host("example.com", app)

        assert proxy.set_scope_calls == []
        spawn.assert_not_called()

    def test_host_already_in_proxy_scope_is_not_duplicated(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=True))
        proxy = _Proxy(scope=["example.com"])
        app = _App(sitemap=_Sitemap(), proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _maybe_auto_scope_host("example.com", app)

        assert proxy.set_scope_calls == []
        spawn.assert_called_once_with("example.com", app)

    def test_proxy_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=True))
        proxy = _Proxy(error=RuntimeError("closed"))
        app = _App(sitemap=_Sitemap(), proxy=proxy)
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _maybe_auto_scope_host("example.com", app)

        assert proxy.set_scope_calls == []
        spawn.assert_called_once_with("example.com", app)

    def test_missing_sitemap_skips_detect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(auto_scope_module, "get_config", lambda: SimpleNamespace(auto_scope=True))
        app = _App(require_error=RuntimeError("no screen"))
        spawn = MagicMock()
        monkeypatch.setattr(auto_scope_module, "_spawn_tech_detect", spawn)

        _maybe_auto_scope_host("example.com", app)

        spawn.assert_not_called()

    def test_maybe_auto_scope_request_extracts_and_delegates(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []
        monkeypatch.setattr(auto_scope_module, "_maybe_auto_scope_host", lambda host, app: seen.append(host))

        _maybe_auto_scope_request("GET http://example.com/a HTTP/1.1\r\nHost: example.com\r\n\r\n", _App())
        _maybe_auto_scope_request("garbage without host", _App())

        assert seen == ["example.com"]


class TestTechDetectAndCache:
    @pytest.mark.asyncio
    async def test_cached_profile_updates_tree_without_fingerprint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cached = {"technologies": ["nginx"]}
        get_cache = MagicMock(return_value=cached)
        fingerprint = AsyncMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", get_cache)
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", fingerprint)
        update = AsyncMock()
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", update)
        app = _App()

        await _tech_detect_and_cache("example.com", app)

        get_cache.assert_called_once_with("example.com")
        fingerprint.assert_not_awaited()
        update.assert_awaited_once_with("example.com", cached, app)

    @pytest.mark.asyncio
    async def test_fingerprint_profile_is_cached_and_applied(self, monkeypatch: pytest.MonkeyPatch) -> None:
        profile = SimpleNamespace(to_context_dict=lambda: {"technologies": ["flask"]})
        run_fp = AsyncMock(return_value=profile)
        cache = MagicMock()
        wait_slot = AsyncMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", MagicMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", run_fp)
        monkeypatch.setattr("pentool.services.tech_detector.cache_tech_profile", cache)
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value="client"))
        monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: False)
        monkeypatch.setattr("pentool.utils.rate_limit.wait_for_slot", wait_slot)
        update = AsyncMock()
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", update)
        app = _App()

        await _tech_detect_and_cache("example.com", app)

        wait_slot.assert_awaited_once_with("https://example.com/")
        run_fp.assert_awaited_once_with("https://example.com/", "client")
        cache.assert_called_once_with("example.com", {"technologies": ["flask"]})
        update.assert_awaited_once_with("example.com", {"technologies": ["flask"]}, app)

    @pytest.mark.asyncio
    async def test_explicit_scheme_url_is_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        run_fp = AsyncMock(return_value={"technologies": []})
        wait_slot = AsyncMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", MagicMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", run_fp)
        monkeypatch.setattr("pentool.services.tech_detector.cache_tech_profile", MagicMock())
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value="client"))
        monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: False)
        monkeypatch.setattr("pentool.utils.rate_limit.wait_for_slot", wait_slot)
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", AsyncMock())

        await _tech_detect_and_cache("http://plain.example.com/app", _App())

        wait_slot.assert_awaited_once_with("http://plain.example.com/app")
        run_fp.assert_awaited_once_with("http://plain.example.com/app", "client")

    @pytest.mark.asyncio
    async def test_lightpanda_fallback_used_when_fingerprint_returns_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fetch_html = AsyncMock(return_value="<html>nginx</html>")
        from_html = AsyncMock(return_value={"technologies": ["nginx"]})
        cache = MagicMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", MagicMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", AsyncMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.fingerprint_from_html", from_html)
        monkeypatch.setattr("pentool.services.tech_detector.cache_tech_profile", cache)
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value="client"))
        monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: True)
        monkeypatch.setattr("pentool.utils.lightpanda.lightpanda_fetch_html", fetch_html)
        monkeypatch.setattr("pentool.utils.rate_limit.wait_for_slot", AsyncMock())
        update = AsyncMock()
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", update)

        await _tech_detect_and_cache("example.com", _App())

        fetch_html.assert_awaited_once_with("https://example.com/", timeout=15.0)
        from_html.assert_awaited_once_with("https://example.com/", "<html>nginx</html>")
        cache.assert_called_once_with("example.com", {"technologies": ["nginx"]})
        update.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_lightpanda_error_leaves_profile_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fetch_html = AsyncMock(side_effect=RuntimeError("lightpanda crashed"))
        cache = MagicMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", MagicMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", AsyncMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.fingerprint_from_html", AsyncMock())
        monkeypatch.setattr("pentool.services.tech_detector.cache_tech_profile", cache)
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value="client"))
        monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: True)
        monkeypatch.setattr("pentool.utils.lightpanda.lightpanda_fetch_html", fetch_html)
        monkeypatch.setattr("pentool.utils.rate_limit.wait_for_slot", AsyncMock())
        update = AsyncMock()
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", update)

        await _tech_detect_and_cache("example.com", _App())

        cache.assert_not_called()
        update.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_profile_is_skipped_without_cache_write(self, monkeypatch: pytest.MonkeyPatch) -> None:
        cache = MagicMock()
        monkeypatch.setattr("pentool.services.tech_detector.get_tech_cache", MagicMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.run_fingerprint", AsyncMock(return_value=None))
        monkeypatch.setattr("pentool.services.tech_detector.fingerprint_from_html", AsyncMock())
        monkeypatch.setattr("pentool.services.tech_detector.cache_tech_profile", cache)
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value="client"))
        monkeypatch.setattr("pentool.utils.lightpanda.is_lightpanda_available", lambda: False)
        monkeypatch.setattr("pentool.utils.rate_limit.wait_for_slot", AsyncMock())
        update = AsyncMock()
        monkeypatch.setattr(auto_scope_module, "_update_target_tree_tech", update)

        await _tech_detect_and_cache("example.com", _App())

        cache.assert_not_called()
        update.assert_not_awaited()


class TestUpdateTargetTreeTech:
    @pytest.mark.asyncio
    async def test_updates_mounted_target_screen(self) -> None:
        calls: list[tuple[str, dict]] = []
        screen = SimpleNamespace(_update_tech_node=lambda host, profile: calls.append((host, profile)))
        app = _App(target_screen=screen)

        await _update_target_tree_tech("example.com", {"technologies": ["nginx"]}, app)

        assert calls == [("example.com", {"technologies": ["nginx"]})]

    @pytest.mark.asyncio
    async def test_missing_screen_is_quiet_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)

        await _update_target_tree_tech("example.com", {"technologies": []}, _App(target_screen=None))

        log.debug.assert_not_called()

    @pytest.mark.asyncio
    async def test_screen_without_update_method_is_noop(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)
        screen = SimpleNamespace()
        app = _App(target_screen=screen)

        await _update_target_tree_tech("example.com", {"technologies": []}, app)

        assert log.debug.call_count == 0
        assert not hasattr(screen, "_update_tech_node")

    @pytest.mark.asyncio
    async def test_screen_lookup_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(auto_scope_module, "log", log)

        await _update_target_tree_tech("example.com", {"technologies": []}, _App(screen_error=RuntimeError("gone")))

        assert "_update_target_tree_tech error" in log.debug.call_args.args[0]
