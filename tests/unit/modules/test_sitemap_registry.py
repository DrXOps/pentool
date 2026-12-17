"""SiteMap registry metadata: what a scan/prioritiser needs to know about a URL.

P1.2 of the discovery-modernization plan: the URL registry carries response and
crawl evidence (status, size, content type, crawl time, forms, first seen) next
to the URL itself. Response bodies and model scores are deliberately NOT here.
"""

from __future__ import annotations

import pytest

from pentool.modules.target import SiteMap
from pentool.utils.parser import ParsedRequest


def _req(url: str, method: str = "GET") -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers={"Host": "a.example"})


async def _open(path: str) -> SiteMap:
    sitemap = SiteMap(path)
    await sitemap.init_db(path)
    return sitemap


@pytest.mark.asyncio
async def test_metadata_is_recorded_and_survives_a_reopen(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    first = await _open(db)
    first.add_request(_req("https://a.example/admin"), count=False, source="recon")
    node = first.record_metadata(
        "a.example",
        "/admin",
        status=403,
        size=512,
        content_type="text/html",
        crawled=True,
        has_form=True,
    )
    assert node is not None
    assert node.last_status == 403 and node.last_size == 512
    assert node.first_seen is not None
    await first.save()
    await first.close()

    second = await _open(db)
    try:
        await second.load()
        loaded = second.get_node("a.example", "/admin")
        assert loaded is not None
        assert loaded.last_status == 403
        assert loaded.last_size == 512
        assert loaded.content_type == "text/html"
        assert loaded.last_crawled_at is not None
        assert loaded.has_form is True
        assert loaded.first_seen is not None
    finally:
        await second.close()


def test_metadata_is_not_written_for_an_unknown_path() -> None:
    sitemap = SiteMap("")
    sitemap.add_request(_req("https://a.example/known"))

    assert sitemap.record_metadata("a.example", "/missing", status=200) is None
    assert sitemap.get_node("a.example", "/missing") is None


def test_first_seen_sticks_to_the_first_registration() -> None:
    sitemap = SiteMap("")
    sitemap.add_request(_req("https://a.example/x"), count=False, source="recon")
    first_seen = sitemap.get_node("a.example", "/x").first_seen
    assert first_seen is not None

    sitemap.add_request(_req("https://a.example/x"), count=True)

    assert sitemap.get_node("a.example", "/x").first_seen == first_seen


@pytest.mark.asyncio
async def test_a_project_database_without_the_metadata_columns_is_upgraded(tmp_path) -> None:  # noqa: ANN001
    """Older projects have the site_map table without the registry columns."""
    import aiosqlite

    db = str(tmp_path / "old.db")
    async with aiosqlite.connect(db) as conn:
        await conn.execute(
            """
            CREATE TABLE site_map (
                id TEXT PRIMARY KEY, host TEXT NOT NULL, path TEXT NOT NULL,
                methods TEXT NOT NULL DEFAULT '[]', request_count INTEGER NOT NULL DEFAULT 0,
                last_seen TEXT NOT NULL, in_scope INTEGER NOT NULL DEFAULT 0,
                source TEXT NOT NULL DEFAULT ''
            )
            """
        )
        await conn.execute(
            "INSERT INTO site_map (id, host, path, methods, request_count, last_seen, in_scope, source) "
            "VALUES ('1', 'a.example', '/old', '[\"GET\"]', 3, '2026-12-01T00:00:00+00:00', 0, '')"
        )
        await conn.commit()

    sitemap = await _open(db)
    try:
        await sitemap.load()
        sitemap.record_metadata("a.example", "/old", status=200, size=10, crawled=True, has_form=True)
        await sitemap.save()
        await sitemap.load()
        node = sitemap.get_node("a.example", "/old")
        assert node is not None
        assert node.last_status == 200
        assert node.last_size == 10
        assert node.has_form is True
        assert node.last_crawled_at is not None
    finally:
        await sitemap.close()


@pytest.mark.asyncio
async def test_metadata_round_trips_through_the_tree_dict(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    sitemap = await _open(db)
    try:
        sitemap.add_request(_req("https://a.example/p"), count=False, source="spider")
        sitemap.record_metadata("a.example", "/p", status=200, size=42, content_type="application/json")
        data = sitemap.export_json()
        node = data["a.example"][0]
        assert node["last_status"] == 200
        assert node["last_size"] == 42
        assert node["content_type"] == "application/json"
        assert node["has_form"] is False
        assert node["first_seen"]
    finally:
        await sitemap.close()
