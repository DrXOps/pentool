"""Where a site-map node came from: traffic, the spider, or Recon.

The Recon screen writes verified endpoints into the same site map as real traffic. The
tree has to tell them apart — a 🛰 badge, a "recon only" filter, and the details panel —
and the mark must survive a project reload, because "Recon found this endpoint" stays true
after a later visit. These tests pin the data layer of that; the tree itself is covered by
`test_target_recon_filter.py`.
"""

from __future__ import annotations

import json

import pytest

from pentool.modules.target import SiteMap, SiteNode
from pentool.utils.parser import ParsedRequest


def _req(url: str, method: str = "GET") -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers={"Host": "a.example"})


def test_a_node_keeps_the_recon_mark_after_later_traffic() -> None:
    sitemap = SiteMap("")
    sitemap.add_request(_req("https://a.example/api/x"), count=False, source="recon")

    node = sitemap.get_paths("a.example")[0]
    assert node.source == "recon"

    # Real traffic hits the same path later: the counter grows, the mark stays.
    sitemap.add_request(_req("https://a.example/api/x"))
    node = sitemap.get_paths("a.example")[0]
    assert node.source == "recon", "визит трафика стёр пометку Recon"
    assert node.request_count == 2


def test_plain_traffic_has_no_source() -> None:
    sitemap = SiteMap("")
    sitemap.add_request(_req("https://a.example/index"))

    assert sitemap.get_paths("a.example")[0].source == ""


def test_the_source_travels_in_the_dict_round_trip() -> None:
    node = SiteNode(host="a.example", path="/x", source="recon")
    assert SiteNode.from_dict(json.loads(json.dumps(node.to_dict()))).source == "recon"


async def test_the_source_survives_a_save_and_load(tmp_path) -> None:
    db = tmp_path / "t.db"
    first = SiteMap(str(db))
    await first.init_db(str(db))
    first.add_request(_req("https://a.example/api/x"), count=False, source="recon")
    await first.save()
    await first.close()

    second = SiteMap(str(db))
    await second.init_db(str(db))
    await second.load()
    try:
        node = second.get_paths("a.example")[0]
        assert node.source == "recon", "пометка Recon потерялась при перезагрузке проекта"
    finally:
        await second.close()


async def test_a_project_database_without_the_column_is_upgraded(tmp_path) -> None:
    """Projects created before 2026-12-01 have no `source` column.

    `CREATE TABLE IF NOT EXISTS` does not add columns, so `init_db` runs an explicit
    ALTER; the old rows load as plain traffic finds instead of failing the whole map.
    """
    import aiosqlite

    db = tmp_path / "old.db"
    async with aiosqlite.connect(db) as conn:
        await conn.execute(
            """
            CREATE TABLE site_map (
                id TEXT PRIMARY KEY, host TEXT NOT NULL, path TEXT NOT NULL,
                methods TEXT NOT NULL DEFAULT '[]', request_count INTEGER NOT NULL DEFAULT 0,
                last_seen TEXT NOT NULL, in_scope INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        await conn.execute(
            "INSERT INTO site_map (id, host, path, methods, request_count, last_seen, in_scope) "
            "VALUES ('1', 'a.example', '/old', '[\"GET\"]', 3, '2026-11-01T00:00:00+00:00', 0)"
        )
        await conn.commit()

    sitemap = SiteMap(str(db))
    await sitemap.init_db(str(db))
    await sitemap.load()
    try:
        node = sitemap.get_paths("a.example")[0]
        assert node.path == "/old"
        assert node.source == "", "старая строка получила непустой источник"
    finally:
        await sitemap.close()


@pytest.mark.parametrize("source", ["", "recon"])
def test_add_request_accepts_both_sources(source: str) -> None:
    sitemap = SiteMap("")
    sitemap.add_request(_req("https://a.example/p"), source=source)
    assert sitemap.get_paths("a.example")[0].source == source
