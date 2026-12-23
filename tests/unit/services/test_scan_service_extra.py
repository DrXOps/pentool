"""Unit tests: services/scan_service.py — crawl/active-scan/AI/sitemap branches.

ScanService is driven with fake ScannerAPI/SpiderAPI doubles, a real EventBus,
an in-memory TargetAPI double for SiteMap writes and monkeypatched network
boundaries (shared HTTP client, AI backend/AIWorker, Lightpanda flag) — no
network, subprocess or real project DB is touched.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.api.scanner_api import ScannerAPI

from pentool.api.spider_api import SpiderAPI
from pentool.core.event_bus import EventBus
from pentool.core.events import (
    FindingDiscovered,
    ScanFinished,
    ScanProgressEvent,
    ScanStarted,
    SpiderFinished,
    UrlCrawled,
)
from pentool.modules.spider import FormField, SpiderEndpoint, SpiderForm, SpiderResult
from pentool.services import scan_service as scan_module
from pentool.services.scan_service import ScanConfig, ScanService
from pentool.utils.parser import ParsedRequest

_ALL_EVENTS = (ScanStarted, ScanFinished, ScanProgressEvent, FindingDiscovered, UrlCrawled, SpiderFinished)


class _FakeHttpClient:
    def __init__(self) -> None:
        self.closed = 0

    async def close(self) -> None:
        self.closed += 1


class _FakeTargetAPI:
    """In-memory TargetAPI double recording SiteMap writes."""

    instances: list["_FakeTargetAPI"] = []

    def __init__(self, db_path: str = "") -> None:
        self.db_path = db_path
        self.loads = 0
        self.saves = 0
        self.closes = 0
        self.added: list[tuple[object, bool, str]] = []
        self.metadata: list[tuple[str, str, bool]] = []
        self.tree: dict = {}
        self.load_error: Exception | None = None
        self.save_error: Exception | None = None
        _FakeTargetAPI.instances.append(self)

    async def load(self) -> None:
        self.loads += 1
        if self.load_error is not None:
            raise self.load_error

    async def save(self) -> None:
        self.saves += 1
        if self.save_error is not None:
            raise self.save_error

    async def close(self) -> None:
        self.closes += 1

    def get_tree(self) -> dict:
        return self.tree

    def add_request(self, req: object, count: bool = True, source: str = "") -> None:
        self.added.append((req, count, source))

    def record_metadata(self, host: str, path: str, crawled: bool = False) -> None:
        self.metadata.append((host, path, crawled))


def _service(on_log: list | None = None):
    logs = on_log if on_log is not None else []
    scanner = MagicMock(spec=ScannerAPI)
    scanner.configure_engine = MagicMock()
    scanner.run_active_on_requests = AsyncMock(return_value=[])
    scanner.save_findings = AsyncMock()
    scanner.request_active_stop = MagicMock()
    spider = MagicMock(spec=SpiderAPI)
    spider.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.com"))
    spider.stop = MagicMock()
    bus = EventBus()
    events: list = []
    for event_type in _ALL_EVENTS:
        bus.subscribe(event_type, events.append)
    service = ScanService(scanner, spider, bus, on_log=logs.append)
    return service, scanner, spider, events, logs


def _patch_http(monkeypatch: pytest.MonkeyPatch) -> _FakeHttpClient:
    fake = _FakeHttpClient()
    monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value=fake))
    return fake


class TestRequestStop:
    def test_request_stop_swallows_scanner_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, scanner, spider, _events, _logs = _service()
        scanner.request_active_stop = MagicMock(side_effect=RuntimeError("engine busy"))
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        service.request_stop()

        assert service._stop_requested is True
        spider.stop.assert_called_once_with()
        assert log.debug.called


class TestRunFlow:
    @pytest.mark.asyncio
    async def test_seed_auth_headers_reused_in_active_scan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, scanner, spider, _events, logs = _service()
        spider.crawl = AsyncMock(
            return_value=SpiderResult(base_url="https://example.com", pages=["https://example.com/p"])
        )
        seed = ParsedRequest(method="GET", url="https://example.com", headers={"Cookie": "sid=1"})
        config = ScanConfig(targets=["https://example.com"], seed_requests=[seed], reuse_sitemap=False)

        findings = await service.run(config)

        assert findings == []
        assert service._auth_headers.get("Cookie") == "sid=1"
        seed_reqs = scanner.run_active_on_requests.call_args.kwargs["seed_requests"]
        assert seed_reqs[0] is seed
        assert any("Reusing 1 auth header(s) in active scan" in line for line in logs)

    @pytest.mark.asyncio
    async def test_stop_requested_after_crawl_returns_empty_and_finishes_early(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_http(monkeypatch)
        service, scanner, _spider, events, logs = _service()

        async def _collect(config):
            service._stop_requested = True
            return ["https://example.com/a"], []

        service._collect_targets = _collect  # type: ignore[method-assign]
        config = ScanConfig(targets=["https://example.com"])

        findings = await service.run(config)

        assert findings == []
        scanner.run_active_on_requests.assert_not_awaited()
        scanner.save_findings.assert_not_awaited()
        finished = [e for e in events if isinstance(e, ScanFinished)]
        assert len(finished) == 1
        assert finished[0].stopped_early is True
        assert finished[0].total_findings == 0
        assert any("STOP" in line and "Scan stopped after crawl" in line for line in logs)

    @pytest.mark.asyncio
    async def test_resume_skips_crawl_and_scans_resume_targets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, scanner, spider, _events, logs = _service()
        config = ScanConfig(
            targets=["https://example.com"],
            resume=True,
            resume_targets=["https://example.com/a", "https://example.com/b"],
            reuse_sitemap=False,
        )

        findings = await service.run(config)

        assert findings == []
        spider.crawl.assert_not_awaited()
        assert any("RESUME" in line and "Skipping crawl — using 2 previously discovered URLs" in line for line in logs)
        scanned_urls = [req.url for req in scanner.run_active_on_requests.call_args.kwargs["seed_requests"]]
        assert scanned_urls == ["https://example.com/a", "https://example.com/b"]


class TestCollectTargets:
    @pytest.mark.asyncio
    async def test_stop_flag_breaks_target_loop_before_crawling(self) -> None:
        service, _scanner, spider, _events, _logs = _service()
        service._stop_requested = True
        config = ScanConfig(targets=["https://example.com", "https://other.com"], reuse_sitemap=False)

        targets, forms = await service._collect_targets(config)

        assert (targets, forms) == ([], [])
        spider.crawl.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_spider_cached_pages_are_reused_without_crawl(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, spider, _events, logs = _service()
        has_cached = MagicMock(return_value=True)
        get_cached = MagicMock(
            return_value=["https://example.com/c1", "https://example.com/c2", "https://example.com/c1"]
        )
        monkeypatch.setattr(SpiderAPI, "has_cached_result", has_cached)
        monkeypatch.setattr(SpiderAPI, "get_cached_pages", get_cached)
        config = ScanConfig(targets=["https://example.com"], reuse_sitemap=False)

        targets, forms = await service._collect_targets(config)

        has_cached.assert_called_once_with("https://example.com")
        get_cached.assert_called_once_with("https://example.com")
        spider.crawl.assert_not_awaited()
        assert targets == ["https://example.com/c1", "https://example.com/c2"]
        assert forms == []
        assert any("using cached pages from Target crawl (3 pages)" in line for line in logs)


class TestSitemapBridge:
    @pytest.mark.asyncio
    async def test_sitemap_urls_for_matching_hosts_dedupes_and_skips_foreign_hosts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        known = _FakeTargetAPI()
        known.tree = {
            "Example.COM": [SimpleNamespace(path="/api"), SimpleNamespace(path="/"), SimpleNamespace(path="/api")],
            "example.com:443": [SimpleNamespace(path="/port")],
            "other.example": [SimpleNamespace(path="/skip")],
        }
        monkeypatch.setattr("pentool.api.target_api.TargetAPI", MagicMock(return_value=known))
        service, _scanner, _spider, _events, _logs = _service()
        config = ScanConfig(targets=["https://example.com"], db_path="proj.db")

        urls = await service._sitemap_urls_for(config, "https://example.com")

        assert urls == [
            "https://Example.COM/api",
            "https://Example.COM/",
            "https://example.com:443/port",
        ]
        assert known.loads == 1
        assert known.closes == 1

    @pytest.mark.asyncio
    async def test_sitemap_urls_for_edge_inputs_and_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, _spider, _events, _logs = _service()
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        assert await service._sitemap_urls_for(ScanConfig(targets=[], db_path=""), "https://example.com") == []
        assert await service._sitemap_urls_for(ScanConfig(targets=[], db_path="proj.db"), "file:///no-host") == []

        broken = _FakeTargetAPI()
        broken.load_error = RuntimeError("db locked")
        monkeypatch.setattr("pentool.api.target_api.TargetAPI", MagicMock(return_value=broken))

        assert await service._sitemap_urls_for(ScanConfig(targets=[], db_path="proj.db"), "https://example.com") == []
        assert broken.closes == 1
        assert any("project SiteMap not read" in str(c) for c in log.warning.call_args_list)

    @pytest.mark.asyncio
    async def test_record_sitemap_urls_skips_non_http_and_writes_metadata(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        api = _FakeTargetAPI()
        monkeypatch.setattr("pentool.api.target_api.TargetAPI", MagicMock(return_value=api))
        service, _scanner, _spider, _events, _logs = _service()
        config = ScanConfig(targets=[], db_path="proj.db")

        await service._record_sitemap_urls(
            config, ["ftp://nope", "https://example.com/a", "", "https://example.com/b"], source="scanner"
        )

        assert api.loads == 1
        assert api.saves == 1
        assert api.closes == 1
        assert [(req.url, count, source) for req, count, source in api.added] == [
            ("https://example.com/a", False, "scanner"),
            ("https://example.com/b", False, "scanner"),
        ]
        assert api.metadata == [("example.com", "/a", False), ("example.com", "/b", False)]

        api_spider = _FakeTargetAPI()
        monkeypatch.setattr("pentool.api.target_api.TargetAPI", MagicMock(return_value=api_spider))
        await service._record_sitemap_urls(config, ["https://example.com/c"], source="spider")
        assert api_spider.metadata == [("example.com", "/c", True)]
        assert api_spider.added[0][2] == "spider"

    @pytest.mark.asyncio
    async def test_record_sitemap_urls_error_is_logged_and_closes_api(self, monkeypatch: pytest.MonkeyPatch) -> None:
        api = _FakeTargetAPI()
        api.save_error = RuntimeError("disk full")
        monkeypatch.setattr("pentool.api.target_api.TargetAPI", MagicMock(return_value=api))
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        service, _scanner, _spider, _events, _logs = _service()

        await service._record_sitemap_urls(
            ScanConfig(targets=[], db_path="proj.db"), ["https://example.com/a"], source="spider"
        )

        assert api.closes == 1
        assert any("crawl results not stored in SiteMap" in str(c) for c in log.warning.call_args_list)


class TestAutoLogin:
    @pytest.mark.asyncio
    async def test_no_targets_or_login_returns_without_calling_login(self, monkeypatch: pytest.MonkeyPatch) -> None:
        build = AsyncMock(return_value={"Cookie": "x=1"})
        monkeypatch.setattr("pentool.utils.auth_login.build_session_headers", build)
        service, _scanner, _spider, _events, _logs = _service()

        await service._try_auto_login(ScanConfig(targets=[], login=("u", "p")))
        await service._try_auto_login(ScanConfig(targets=["https://example.com"], login=None))

        build.assert_not_awaited()
        assert service._auth_headers == {}

    @pytest.mark.asyncio
    async def test_successful_login_sets_auth_headers_and_logs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        build = AsyncMock(return_value={"Cookie": "sid=9"})
        monkeypatch.setattr("pentool.utils.auth_login.build_session_headers", build)
        service, _scanner, _spider, _events, logs = _service()

        await service._try_auto_login(ScanConfig(targets=["https://example.com"], login=("u", "p")))

        assert service._auth_headers == {"Cookie": "sid=9"}
        build.assert_awaited_once_with(url="https://example.com", username="u", password="p", use_cache=True)
        assert any("auto-login established session for https://example.com (1 header(s))" in line for line in logs)

    @pytest.mark.asyncio
    async def test_login_error_is_logged_not_raised(self, monkeypatch: pytest.MonkeyPatch) -> None:
        build = AsyncMock(side_effect=RuntimeError("csrf form missing"))
        monkeypatch.setattr("pentool.utils.auth_login.build_session_headers", build)
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        service, _scanner, _spider, _events, logs = _service()

        await service._try_auto_login(ScanConfig(targets=["https://example.com"], login=("u", "p")))

        assert service._auth_headers == {}
        assert any("auto-login failed" in str(c) for c in log.warning.call_args_list)
        assert any("auto-login failed: csrf form missing" in line for line in logs)


class TestActiveScanCallbacksAndForms:
    @pytest.mark.asyncio
    async def test_progress_request_fingerprint_callbacks_and_form_handling(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        http = _patch_http(monkeypatch)
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        service, scanner, _spider, events, logs = _service()
        seen: dict = {}

        async def fake_active(**kwargs):
            seen.update(kwargs)
            kwargs["on_progress"](1, 2)
            assert kwargs["on_request"]("https://example.com", "sqli", "q") is None
            kwargs["on_fingerprint"](SimpleNamespace(waf="Cloudflare"))
            return []

        scanner.run_active_on_requests = AsyncMock(side_effect=fake_active)

        class _BadForm:
            @property
            def action(self) -> str:
                raise RuntimeError("bad form data")

        forms = [
            SpiderForm(action="https://example.com/post", method="POST", fields=[FormField(name="a", value="")]),
            SpiderForm(action="https://example.com/logout", method="POST", fields=[FormField(name="a", value="1")]),
            SpiderForm(action="/relative", method="POST", fields=[FormField(name="x")]),
            SpiderForm(action="https://example.com/nofields", method="POST", fields=[]),
            _BadForm(),
        ]
        config = ScanConfig(targets=["https://example.com"])

        findings = await service._run_active_scan(config, ["https://example.com"], {}, post_forms=forms)

        assert findings == []
        assert http.closed == 1
        seed_urls = [req.url for req in seen["seed_requests"]]
        assert seed_urls == ["https://example.com", "https://example.com/post"]
        post_req = seen["seed_requests"][1]
        assert post_req.method == "POST"
        assert post_req.body == "a=test"
        assert any("skip POST https://example.com/logout (destructive action)" in line for line in logs)
        assert any("POST form skipped (bad form data)" in str(c) for c in log.debug.call_args_list)
        progress = [e for e in events if isinstance(e, ScanProgressEvent)]
        assert any(e.done == 1 and e.total == 2 for e in progress)
        assert callable(seen["on_fingerprint"])
        scanner.save_findings.assert_awaited_once_with([])

    @pytest.mark.asyncio
    async def test_seed_requests_are_merged_with_crawled_targets(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, scanner, _spider, _events, _logs = _service()
        seed = ParsedRequest(method="POST", url="https://example.com/login", headers={}, body="u=a")
        config = ScanConfig(targets=["https://example.com"], seed_requests=[seed])

        await service._run_active_scan(config, ["https://example.com", "https://example.com/new"], {})

        reqs = scanner.run_active_on_requests.call_args.kwargs["seed_requests"]
        assert reqs[0] is seed
        assert [req.url for req in reqs] == [
            "https://example.com/login",
            "https://example.com",
            "https://example.com/new",
        ]
        assert reqs[1].method == "GET"


class _FakeAIWorker:
    instances: list["_FakeAIWorker"] = []
    mode = "success"

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self._waf_bypass_queue = None
        _FakeAIWorker.instances.append(self)

    async def run(self):
        if _FakeAIWorker.mode == "timeout":
            raise asyncio.TimeoutError()
        if _FakeAIWorker.mode == "error":
            self.kwargs["on_ai_action"]()
            raise RuntimeError("worker crashed")
        self.kwargs["on_log"]("[dim]AI worker log[/dim]")
        self.kwargs["on_ai_action"]()
        await self.kwargs["on_endpoint"]("https://example.com/ai-ep")
        await self.kwargs["on_endpoint"]("https://example.com/ai-ep")
        await self.kwargs["on_endpoint"]("https://example.com/ai-bad")
        return ["https://example.com/ai-ep"]


class TestAiWorker:
    @pytest.mark.asyncio
    async def test_ai_worker_lifecycle_endpoints_and_actions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, scanner, spider, _events, logs = _service()
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        ensure_backend = AsyncMock(return_value=SimpleNamespace(name="fake-backend"))
        monkeypatch.setattr("pentool.services.ai.factory.ensure_backend", ensure_backend)
        _FakeAIWorker.instances.clear()
        _FakeAIWorker.mode = "success"
        monkeypatch.setattr("pentool.modules.scanner.ai_worker.AIWorker", _FakeAIWorker)

        async def fake_crawl(base_url, extra_headers=None, db_path=None, use_cache=True):
            if "ai-bad" in base_url:
                raise RuntimeError("crawl exploded")
            return SpiderResult(base_url=base_url, pages=[base_url + "/p"])

        spider.crawl = AsyncMock(side_effect=fake_crawl)
        real_crawl_target = service._crawl_target

        async def flaky_crawl_target(base_url, config, targets, forms):
            if "ai-bad" in base_url:
                raise RuntimeError("crawl exploded")
            return await real_crawl_target(base_url, config, targets, forms)

        service._crawl_target = flaky_crawl_target  # type: ignore[method-assign]
        actions: list[int] = []
        config = ScanConfig(
            targets=["https://example.com"],
            use_ai=True,
            on_ai_action=lambda: actions.append(1),
        )

        await service._run_active_scan(config, ["https://example.com"], {})

        ensure_backend.assert_awaited_once_with(_force=True)
        worker = _FakeAIWorker.instances[0]
        assert worker.kwargs["target_urls"] == ["https://example.com"]
        assert worker.kwargs["tech_profile"] is None
        assert worker._waf_bypass_queue is not None
        assert isinstance(worker.kwargs["tech_ready_event"], asyncio.Event)
        assert worker.kwargs["shared_techref"] == []
        assert actions == [1]
        assert any("AI endpoint: https://example.com/ai-ep — crawling" in line for line in logs)
        assert any("AI: crawled 2 page(s) from https://example.com/ai-ep" in line for line in logs)
        assert any("AI: added 1 discovered URL(s) to scan results" in line for line in logs)
        assert any(line == "[dim]AI worker log[/dim]" for line in logs)
        assert any(
            "AI endpoint crawl error" in str(c) and str(c.args[1]) == "crawl exploded" for c in log.debug.call_args_list
        )
        crawled_urls = [call.args[0] for call in spider.crawl.await_args_list]
        assert crawled_urls == ["https://example.com/ai-ep"]

    @pytest.mark.asyncio
    async def test_ai_worker_skipped_without_backend(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, _scanner, _spider, _events, logs = _service()
        monkeypatch.setattr("pentool.services.ai.factory.ensure_backend", AsyncMock(return_value=None))
        _FakeAIWorker.instances.clear()
        monkeypatch.setattr("pentool.modules.scanner.ai_worker.AIWorker", _FakeAIWorker)
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        findings = await service._run_active_scan(
            ScanConfig(targets=["https://example.com"], use_ai=True), ["https://example.com"], {}
        )

        assert findings == []
        assert _FakeAIWorker.instances == []
        assert any("AIWORKER: skipped — backend not available" in str(c) for c in log.info.call_args_list)
        assert not any("AI: added" in line for line in logs)

    @pytest.mark.asyncio
    async def test_ai_worker_init_error_is_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, _scanner, _spider, _events, logs = _service()
        monkeypatch.setattr("pentool.services.ai.factory.ensure_backend", AsyncMock(return_value=object()))
        monkeypatch.setattr(
            "pentool.modules.scanner.ai_worker.AIWorker", MagicMock(side_effect=RuntimeError("no ai worker"))
        )
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        findings = await service._run_active_scan(
            ScanConfig(targets=["https://example.com"], use_ai=True), ["https://example.com"], {}
        )

        assert findings == []
        assert any("AIWorker init failed" in str(c) for c in log.warning.call_args_list)
        assert any("AIWorker init error: no ai worker" in line for line in logs)

    @pytest.mark.asyncio
    async def test_ai_worker_timeout_and_generic_error_are_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_http(monkeypatch)
        service, _scanner, _spider, _events, logs = _service()
        monkeypatch.setattr("pentool.services.ai.factory.ensure_backend", AsyncMock(return_value=object()))
        _FakeAIWorker.instances.clear()
        monkeypatch.setattr("pentool.modules.scanner.ai_worker.AIWorker", _FakeAIWorker)
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        _FakeAIWorker.mode = "timeout"
        findings = await service._run_active_scan(
            ScanConfig(targets=["https://example.com"], use_ai=True), ["https://example.com"], {}
        )
        assert findings == []
        assert any("AIWORKER: timed out" in str(c) for c in log.warning.call_args_list)

        log.reset_mock()
        _FakeAIWorker.mode = "error"
        findings = await service._run_active_scan(
            ScanConfig(targets=["https://example.com"], use_ai=True), ["https://example.com"], {}
        )
        assert findings == []
        assert any(
            "AIWORKER: result error" in str(c) and str(c.args[1]) == "worker crashed"
            for c in log.warning.call_args_list
        )
        assert not any("AI: added" in line for line in logs)


class TestCrawlTarget:
    @pytest.mark.asyncio
    async def test_default_ports_are_stripped_before_crawl(self) -> None:
        service, _scanner, spider, _events, _logs = _service()
        spider.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.com/path"))
        targets: list[str] = []
        forms: list = []
        config = ScanConfig(targets=["https://example.com/path"])

        await service._crawl_target("https://example.com:443/path", config, targets, forms)
        await service._crawl_target("http://example.com:80/x", config, targets, forms)

        first_urls = [call.args[0] for call in spider.crawl.await_args_list]
        assert first_urls == ["https://example.com/path", "http://example.com/x"]
        assert targets[0] == "https://example.com/path"
        assert "http://example.com/x" in targets
        assert forms == []

    @pytest.mark.asyncio
    async def test_seed_auth_headers_forwarded_to_spider(self) -> None:
        service, _scanner, spider, _events, _logs = _service()
        seed = ParsedRequest(
            method="GET",
            url="https://example.com",
            headers={"Cookie": "sid=1", "Authorization": "Bearer tok", "X-Other": "ignored"},
        )
        config = ScanConfig(targets=["https://example.com"], seed_requests=[seed])

        await service._crawl_target("https://example.com", config, [], [])

        extra_headers = spider.crawl.await_args.kwargs["extra_headers"]
        assert extra_headers.get("Cookie") == "sid=1"
        assert extra_headers.get("Authorization") == "Bearer tok"
        assert "X-Other" not in extra_headers
        assert spider.crawl.await_args.kwargs["use_cache"] is True
        assert spider.crawl.await_args.kwargs["db_path"] == ""

    @pytest.mark.asyncio
    async def test_unexpected_crawl_return_type_is_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, spider, _events, _logs = _service()
        spider.crawl = AsyncMock(return_value=["https://example.com/page"])
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        targets: list[str] = []

        await service._crawl_target("https://example.com", ScanConfig(targets=["https://example.com"]), targets, [])

        assert targets == []
        assert any(
            "unexpected crawl return type" in str(c) and c.args[1:] == ("list",) for c in log.warning.call_args_list
        )

    @pytest.mark.asyncio
    async def test_hybrid_js_crawl_merges_pages_endpoints_and_session(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, spider, _events, logs = _service()
        main_result = SpiderResult(
            base_url="https://example.com",
            pages=["https://example.com"],
            endpoints=[SpiderEndpoint(url="https://example.com/api")],
            auth_headers={"Cookie": "main=1"},
        )
        spider.crawl = AsyncMock(return_value=main_result)
        js_result = SpiderResult(
            base_url="https://example.com",
            pages=["https://example.com/js-page", "https://example.com"],
            endpoints=[SpiderEndpoint(url="https://example.com/api"), SpiderEndpoint(url="https://example.com/js-api")],
            auth_headers={"Cookie": "js=1"},
        )
        js_instance = SimpleNamespace(crawl=AsyncMock(return_value=js_result))
        spider_cls = MagicMock(return_value=js_instance)
        spider_config_cls = MagicMock(return_value="js-config")
        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", spider_cls)
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", spider_config_cls)
        monkeypatch.setattr(scan_module, "is_lightpanda_available", lambda: True)
        targets: list[str] = []
        config = ScanConfig(targets=["https://example.com"], hybrid_js=True)

        await service._crawl_target("https://example.com", config, targets, [])

        spider_config_cls.assert_called_once_with(js_render=True)
        spider_cls.assert_called_once_with(config="js-config")
        assert main_result.pages == ["https://example.com", "https://example.com/js-page"]
        assert [e.url for e in main_result.endpoints] == [
            "https://example.com/api",
            "https://example.com/js-api",
        ]
        assert service._auth_headers == {"Cookie": "js=1"}
        assert any("hybrid crawl recovered 2 extra page(s)" in line for line in logs)
        assert "https://example.com/js-page" in targets
        assert "https://example.com/js-api" in targets

    @pytest.mark.asyncio
    async def test_hybrid_js_crawl_failure_is_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, spider, _events, logs = _service()
        spider.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.com", pages=[]))
        js_instance = SimpleNamespace(crawl=AsyncMock(side_effect=RuntimeError("js engine crashed")))
        monkeypatch.setattr("pentool.api.spider_api.SpiderAPI", MagicMock(return_value=js_instance))
        monkeypatch.setattr("pentool.api.spider_api.SpiderConfig", MagicMock())
        monkeypatch.setattr(scan_module, "is_lightpanda_available", lambda: True)
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)

        await service._crawl_target(
            "https://example.com", ScanConfig(targets=["https://example.com"], hybrid_js=True), [], []
        )

        assert any("hybrid JS crawl failed" in str(c) for c in log.warning.call_args_list)
        assert any("JS crawl warn:" in line and "js engine crashed" in line for line in logs)

    @pytest.mark.asyncio
    async def test_forms_and_endpoints_are_filtered_and_emitted(self) -> None:
        service, _scanner, spider, events, _logs = _service()
        get_form = SpiderForm(action="https://example.com/search", method="GET", fields=[FormField(name="q", value="")])
        post_form = SpiderForm(
            action="https://example.com/post", method="POST", fields=[FormField(name="a", value="x")]
        )
        relative_form = SpiderForm(action="/relative", method="GET", fields=[FormField(name="q")])
        foreign_form = SpiderForm(action="https://other.com/form", method="GET", fields=[FormField(name="q")])
        spider.crawl = AsyncMock(
            return_value=SpiderResult(
                base_url="https://example.com",
                pages=["https://example.com/page", "https://other.com/ext", "/no-host"],
                forms=[relative_form, foreign_form, get_form, post_form],
                endpoints=[
                    SpiderEndpoint(url="https://example.com/api"),
                    SpiderEndpoint(url="https://other.com/out"),
                    SpiderEndpoint(url="/relative-endpoint"),
                    SpiderEndpoint(url="https://example.com/api"),
                ],
                js_files=["https://example.com/app.js"],
            )
        )
        targets: list[str] = []
        forms: list = []

        await service._crawl_target("https://example.com", ScanConfig(targets=["https://example.com"]), targets, forms)

        assert "https://example.com/search?q=test" in targets
        assert "https://example.com/post" in targets
        assert "https://example.com/api" in targets
        assert "https://example.com/page" in targets
        assert "/no-host" in targets
        assert "https://other.com/ext" not in targets
        assert "https://other.com/out" not in targets
        assert "https://other.com/form" not in targets
        assert "/relative" not in targets
        assert "/relative-endpoint" not in targets
        assert targets.count("https://example.com/api") == 1
        assert forms == [post_form]

        crawled = [e for e in events if isinstance(e, UrlCrawled)]
        crawled_urls = [e.url for e in crawled]
        assert "https://example.com/search?q=test" in crawled_urls
        assert "https://example.com/post" in crawled_urls
        assert "https://example.com/api" in crawled_urls
        assert "https://example.com/page" in crawled_urls
        assert all(e.source == "spider" for e in crawled)
        finished = [e for e in events if isinstance(e, SpiderFinished)]
        assert len(finished) == 1
        assert finished[0].pages_count == 3
        assert finished[0].forms_count == 4
        assert finished[0].endpoints_count == 4

    @pytest.mark.asyncio
    async def test_crawl_exception_keeps_base_url_and_logs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        service, _scanner, spider, _events, logs = _service()
        spider.crawl = AsyncMock(side_effect=RuntimeError("connection refused"))
        log = MagicMock()
        monkeypatch.setattr(scan_module, "logger", log)
        targets = ["https://existing.example"]

        await service._crawl_target("https://example.com", ScanConfig(targets=["https://example.com"]), targets, [])

        assert targets == ["https://existing.example", "https://example.com"]
        assert any(
            "_crawl_target error for" in str(c) and c.args[1] == "https://example.com"
            for c in log.warning.call_args_list
        )
        assert any("CRAWL warn:" in line and "connection refused" in line for line in logs)
