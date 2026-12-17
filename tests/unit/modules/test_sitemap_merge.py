"""SiteMap reads and writes do not lose live nodes.

Owner report (2026-12-17): "the SiteMap stopped filling in real time". Two
storage-level hazards backed that report:

* `load()` used to `clear()` the in-memory map before inserting the database
  rows — anything added since the last flush (a Recon run while Target was lazy,
  traffic captured during the first read) was gone after any re-read;
* `save()` iterated the live dicts across `await` points — a request arriving
  during the write mutated the dict being traversed.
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
async def test_load_keeps_nodes_added_while_the_project_is_open(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    sitemap = await _open(db)
    try:
        sitemap.add_request(_req("https://a.example/from-recon"), count=False, source="recon")

        await sitemap.load()

        paths = {node.path for node in sitemap.get_paths("a.example")}
        assert "/from-recon" in paths, f"the re-read dropped a node that was in memory: {paths}"
        node = next(node for node in sitemap.get_paths("a.example") if node.path == "/from-recon")
        assert node.source == "recon", "the in-memory source mark was lost on the read"
    finally:
        await sitemap.close()


@pytest.mark.asyncio
async def test_load_merges_history_with_the_live_map(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    first = await _open(db)
    first.add_request(_req("https://a.example/from-history"), count=False, source="recon")
    await first.save()
    await first.close()

    second = await _open(db)
    try:
        second.add_request(_req("https://a.example/from-this-session"), count=False, source="recon")

        await second.load()

        paths = {node.path for node in second.get_paths("a.example")}
        assert {"/from-history", "/from-this-session"} <= paths, f"history or live nodes missing: {paths}"
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_the_live_node_wins_when_both_sides_know_the_path(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    first = await _open(db)
    first.add_request(_req("https://a.example/same", method="GET"))
    await first.save()
    await first.close()

    second = await _open(db)
    try:
        second.add_request(_req("https://a.example/same", method="POST"), count=False, source="recon")
        second.set_in_scope("a.example", True)

        await second.load()

        nodes = second.get_paths("a.example")
        assert len(nodes) == 1, "the merge duplicated the node"
        node = nodes[0]
        assert node.methods == {"GET", "POST"}, f"methods were not merged: {node.methods}"
        assert node.source == "recon", "the live Recon mark was replaced by the empty DB one"
        assert node.in_scope is True, "the in-memory scope flag was lost"
        assert second.is_in_scope("a.example") is True
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_save_snapshot_survives_a_node_added_during_the_write(tmp_path) -> None:  # noqa: ANN001
    db = str(tmp_path / "p.db")
    sitemap = await _open(db)
    try:
        sitemap.add_request(_req("https://a.example/first"), count=False, source="recon")
        original = sitemap._db.execute
        injected = {"done": False}

        def execute(sql, *args, **kwargs):  # noqa: ANN001, ANN202
            if not injected["done"]:
                injected["done"] = True
                # A request arrives while the snapshot is being written.
                sitemap.add_request(_req("https://a.example/during-save"), count=False, source="recon")
            return original(sql, *args, **kwargs)

        sitemap._db.execute = execute  # type: ignore[method-assign]
        await sitemap.save()
        sitemap._db.execute = original  # type: ignore[method-assign]

        paths = {node.path for node in sitemap.get_paths("a.example")}
        assert "/during-save" in paths, "the node added during the write was lost from memory"
        await sitemap.save()
    finally:
        await sitemap.close()

    reader = await _open(db)
    try:
        await reader.load()
        paths = {node.path for node in reader.get_paths("a.example")}
        assert {"/first", "/during-save"} <= paths, f"the next flush did not persist both: {paths}"
    finally:
        await reader.close()
