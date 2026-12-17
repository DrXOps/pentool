"""Crawl cache: a crawl survives a restart and can be reused by Scanner/Target.

P1.4 of the discovery-modernization plan. The crawler used to keep its last result
in a process-level dict; after a restart Scanner crawled the whole host again
even though the project's SiteMap still knew the pages.
"""

from __future__ import annotations

import pytest

from pentool.api.spider_api import _result_from_payload, _result_to_payload
from pentool.modules.spider import FormField, SpiderEndpoint, SpiderForm, SpiderResult
from pentool.storage.crawl_cache import CrawlCache

HOST = "cache-host.example"


def _result() -> SpiderResult:
    result = SpiderResult(
        base_url=f"https://{HOST}/",
        pages=[f"https://{HOST}/", f"https://{HOST}/admin"],
        js_files=[f"https://{HOST}/app.js"],
    )
    result.forms.append(
        SpiderForm(
            action=f"https://{HOST}/login",
            method="POST",
            page_url=f"https://{HOST}/",
            fields=[FormField(name="user", type="text", value="a"), FormField(name="pass", type="password")],
        )
    )
    result.endpoints.append(
        SpiderEndpoint(
            url=f"https://{HOST}/api/users",
            source="js",
            method="GET",
            params=["id"],
            headers={"X-Test": "1"},
        )
    )
    result.auth_headers = {"Cookie": "secret=1"}
    return result


@pytest.mark.asyncio
async def test_the_crawl_result_round_trips_through_the_project_db(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    cache = CrawlCache(db_path=db)
    try:
        assert await cache.save_payload(HOST, _result_to_payload(_result())) is True
    finally:
        await cache.close()

    reader = CrawlCache(db_path=db)
    try:
        payload = await reader.load_payload(HOST)
    finally:
        await reader.close()

    assert payload is not None
    loaded = _result_from_payload(payload)
    assert loaded.pages == [f"https://{HOST}/", f"https://{HOST}/admin"]
    assert loaded.js_files == [f"https://{HOST}/app.js"]
    assert [(f.action, f.method, len(f.fields)) for f in loaded.forms] == [(f"https://{HOST}/login", "POST", 2)]
    assert [(e.url, e.source, e.params, e.headers) for e in loaded.endpoints] == [
        (f"https://{HOST}/api/users", "js", ["id"], {"X-Test": "1"})
    ]
    assert "auth_headers" not in payload and loaded.auth_headers == {}, "auth headers must not be persisted"


@pytest.mark.asyncio
async def test_a_stale_crawl_result_is_not_returned(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    cache = CrawlCache(db_path=db)
    try:
        await cache.save_payload(HOST, _result_to_payload(_result()))
        fresh = await cache.load_payload(HOST, max_age_seconds=3600)
        stale = await cache.load_payload(HOST, max_age_seconds=-1)
    finally:
        await cache.close()

    assert fresh is not None
    assert stale is None, "a crawl older than the TTL must not be reused"


@pytest.mark.asyncio
async def test_spider_api_reuses_a_cached_crawl_and_stores_a_new_one(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    from pentool.api.spider_api import SpiderAPI
    from pentool.modules.spider import AsyncSpider

    db = str(tmp_path / "p.db")
    cache = CrawlCache(db_path=db)
    await cache.save_payload(HOST, _result_to_payload(_result()))
    await cache.close()

    api = SpiderAPI()
    crawls: list[str] = []

    async def fake_crawl(self, url):  # noqa: ANN001, ANN202
        crawls.append(url)
        return _result()

    async def fake_discover(url, db_path):  # noqa: ANN001, ANN202
        return {}

    monkeypatch.setattr(AsyncSpider, "__init__", lambda self, *a, **k: None)
    monkeypatch.setattr(AsyncSpider, "crawl", fake_crawl)
    monkeypatch.setattr(api, "_discover_auth_headers", fake_discover)

    first = await api.crawl(f"https://{HOST}/", db_path=db, use_cache=True)
    assert first.pages, "the cached result was not returned"
    assert crawls == [], "a cached crawl re-crawled the host anyway"

    # Without the cache flag the crawl runs and refreshes the stored result.
    api._last_results.clear()
    second = await api.crawl(f"https://{HOST}/", db_path=db, use_cache=False)
    assert second.pages
    assert crawls == [f"https://{HOST}/"]
    reader = CrawlCache(db_path=db)
    try:
        assert await reader.load_payload(HOST) is not None
    finally:
        await reader.close()
    # Leave no trace in the process-wide cache for later tests.
    SpiderAPI._last_results.pop(HOST, None)
