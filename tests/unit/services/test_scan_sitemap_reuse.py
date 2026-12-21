"""Scanner ↔ SiteMap: one shared discovery registry for Recon, Spider and Scanner.

Recon (wordlist, robots, JS literals), Target's crawler and the proxy all write
into the project's SiteMap. The Scanner used to crawl every target from scratch,
so endpoints Recon had already found were never scanned and the crawl results
were visible only in Target. Now:

* the target host is written into the SiteMap at scan start (a scan with zero
  findings still leaves the host in Target);
* a non-trivial SiteMap for the target seeds the scan instead of a fresh crawl;
* crawl results are written back into the SiteMap for Recon and later scans.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from pentool.core.event_bus import EventBus
from pentool.core.events import UrlCrawled
from pentool.modules.spider import SpiderResult

# Scanner is PRO: the core CI job has no `pro/` checkout (same guard as the other Scanner tests).
try:
    from pentool.services.scan_service import ScanConfig, ScanService
except ModuleNotFoundError:  # pragma: no cover - core CI only
    pytest.skip("PRO tree not checked out", allow_module_level=True)


def _service(spider=None):
    scanner_api = AsyncMock()
    scanner_api.run_active_on_requests = AsyncMock(return_value=[])
    scanner_api.save_findings = AsyncMock(return_value=None)
    scanner_api.configure_engine = Mock(return_value=None)
    scanner_api.request_active_stop = Mock(return_value=None)
    bus = EventBus()
    return ScanService(scanner_api, spider or AsyncMock(), bus), scanner_api, bus


@pytest.mark.asyncio
async def test_scan_start_writes_the_target_host_into_the_sitemap(tmp_path) -> None:  # noqa: ANN001
    from pentool.api.target_api import TargetAPI

    db = str(tmp_path / "project.db")
    service, _scanner, _bus = _service()
    spider = AsyncMock()
    spider.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.com", pages=[]))
    service._spider = spider

    await service.run(
        ScanConfig(
            targets=["https://example.com"],
            db_path=db,
            check_names=["xss"],
            reuse_sitemap=False,
        )
    )

    api = TargetAPI(db_path=db)
    try:
        await api.load()
        hosts = api.get_hosts()
        nodes = api.get_paths("example.com")
    finally:
        await api.close()
    assert "example.com" in hosts, f"target host missing from the SiteMap: {hosts}"
    assert any(node.path == "/" for node in nodes), "the target root was not registered"


@pytest.mark.asyncio
async def test_scan_reuses_a_sitemap_with_paths_instead_of_crawling(tmp_path) -> None:  # noqa: ANN001
    from pentool.api.target_api import TargetAPI

    from pentool.utils.parser import ParsedRequest

    db = str(tmp_path / "project.db")
    api = TargetAPI(db_path=db)
    await api.load()
    api.add_request(ParsedRequest(method="GET", url="https://example.com/admin"), count=False, source="recon")
    await api.save()
    await api.close()

    spider = AsyncMock()
    spider.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.com", pages=[]))
    service, scanner, bus = _service(spider)
    seen: list[UrlCrawled] = []
    bus.subscribe(UrlCrawled, seen.append)

    await service.run(
        ScanConfig(targets=["https://example.com"], db_path=db, check_names=["xss"])
    )

    spider.crawl.assert_not_awaited()
    _, kwargs = scanner.run_active_on_requests.call_args
    targets = [req.url for req in kwargs["seed_requests"]]
    assert "https://example.com/admin" in targets, f"Recon endpoint was not scanned: {targets}"
    assert any("example.com/admin" in event.url for event in seen), "the reused URL was not announced"


@pytest.mark.asyncio
async def test_scan_still_crawls_when_the_sitemap_only_has_the_root(tmp_path) -> None:  # noqa: ANN001
    from pentool.api.target_api import TargetAPI

    from pentool.utils.parser import ParsedRequest

    db = str(tmp_path / "project.db")
    api = TargetAPI(db_path=db)
    await api.load()
    api.add_request(ParsedRequest(method="GET", url="https://example.com/"))
    await api.save()
    await api.close()

    spider = AsyncMock()
    spider.crawl = AsyncMock(
        return_value=SpiderResult(base_url="https://example.com", pages=["https://example.com/found"])
    )
    service, scanner, _bus = _service(spider)

    await service.run(ScanConfig(targets=["https://example.com"], db_path=db, check_names=["xss"]))

    spider.crawl.assert_awaited()
    _, kwargs = scanner.run_active_on_requests.call_args
    targets = [req.url for req in kwargs["seed_requests"]]
    assert "https://example.com/found" in targets


@pytest.mark.asyncio
async def test_crawl_results_are_written_into_the_sitemap(tmp_path) -> None:  # noqa: ANN001
    from pentool.api.target_api import TargetAPI

    db = str(tmp_path / "project.db")
    spider = AsyncMock()
    spider.crawl = AsyncMock(
        return_value=SpiderResult(base_url="https://example.com", pages=["https://example.com/found"])
    )
    service, _scanner, _bus = _service(spider)

    await service.run(
        ScanConfig(
            targets=["https://example.com"],
            db_path=db,
            check_names=["xss"],
            reuse_sitemap=False,
        )
    )

    api = TargetAPI(db_path=db)
    try:
        await api.load()
        paths = {node.path for node in api.get_paths("example.com")}
    finally:
        await api.close()
    assert "/found" in paths, f"crawl result not stored in the SiteMap: {sorted(paths)}"
