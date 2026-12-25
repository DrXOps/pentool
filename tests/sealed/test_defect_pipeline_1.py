"""Sealed acceptance tests for DEFECT-PIPELINE-1: Stop persists findings, SiteMap keeps
query variants and POST forms, OAST received counters come from the polling helper, the
OOB poll is non-blocking, and the Option A scope filter (PIPE-4).

SPEC: pentool/develop/specs/DEFECT-PIPELINE-1.md (§3-§7, §9.1).

PRO-gated at module level (skips on a core-only checkout). Offline: real temp project
SQLite databases via `pentool.core.db_schema.init_db`, stubbed scanner/spider doubles,
no network and no real crawls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
import types
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

pytest.importorskip("pentool.modules.scanner.oob")
pytest.importorskip("pentool.modules.scanner.engine")

from pentool.api.scanner_api import ScannerAPI  # noqa: E402
from pentool.api.spider_api import SpiderAPI  # noqa: E402
from pentool.api.target_api import TargetAPI  # noqa: E402
from pentool.core.config import Config, override_config  # noqa: E402
from pentool.core.db_schema import init_db  # noqa: E402
from pentool.core.event_bus import EventBus  # noqa: E402
from pentool.core.events import FindingDiscovered, ScanFinished  # noqa: E402
from pentool.modules.scanner.base import Finding  # noqa: E402
from pentool.modules.scanner.engine import ScanEngine  # noqa: E402
from pentool.modules.scanner.oob import OOBHelper  # noqa: E402
from pentool.modules.spider import FormField, SpiderForm, SpiderResult  # noqa: E402
from pentool.modules.target import SiteMap  # noqa: E402
from pentool.services import project_settings  # noqa: E402
from pentool.services.scan_service import ScanConfig, ScanService  # noqa: E402
from pentool.utils.parser import ParsedRequest  # noqa: E402

# ── Offline boundaries and helpers ────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path):
    """Deterministic config: no project DB restore, OAST off, no update HTTP."""
    cfg = Config(
        db_path=str(tmp_path / "sealed.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19090,
        check_updates=False,
        recent_projects=[],
        oast_enabled=False,
        collaborator_url="",
    )
    with override_config(cfg):
        yield


def _req(url: str, method: str = "GET", body: str = "") -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers={"Host": "example.com"}, body=body)


def _patch_http(monkeypatch) -> types.SimpleNamespace:
    """Shared HTTP client boundary used by ScanService.run/_run_active_scan."""
    fake = types.SimpleNamespace(close=AsyncMock())

    async def _close():
        return None

    fake.close = _close
    monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", MagicMock(return_value=fake))
    return fake


def _spider_mock(result: SpiderResult | None = None, *, crawl_raises: bool = False) -> MagicMock:
    spider = MagicMock(spec=SpiderAPI)
    if crawl_raises:
        spider.crawl = AsyncMock(side_effect=AssertionError("crawl must not run on the reuse/cached branch"))
    else:
        spider.crawl = AsyncMock(return_value=result or SpiderResult(base_url="https://example.com", pages=[]))
    spider.stop = MagicMock()
    return spider


def _stub_scanner(*, captured: dict | None = None, last_oob_interaction_id: int = 0):
    """Stub ScannerAPI double recording its seed requests and OAST last id."""

    class _StubScanner:
        def __init__(self) -> None:
            self.last_oob_interaction_id = last_oob_interaction_id
            self.configure_engine = MagicMock()
            self.save_findings = AsyncMock(return_value=None)
            self.request_active_stop = MagicMock()
            self.get_findings = Mock(return_value=[])
            self.seed_requests: list = []

        async def run_active_on_requests(self, *args, **kwargs):
            self.seed_requests = list(kwargs.get("seed_requests", []))
            if captured is not None:
                captured["seed_requests"] = list(self.seed_requests)
                captured["kwargs"] = dict(kwargs)
            return []

    return _StubScanner()


def _service(scanner=None, spider=None, logs: list[str] | None = None) -> ScanService:
    if scanner is None:
        scanner = _stub_scanner()
    if spider is None:
        spider = _spider_mock()
    return ScanService(scanner, spider, EventBus(), on_log=(logs.append if logs is not None else None))


async def _close_sitemap(site_map: SiteMap) -> None:
    close = getattr(site_map, "close", None)
    if close is not None:
        await close()


async def _node_at(db_path: str, host: str, path: str):
    site_map = SiteMap(db_path=db_path)
    await site_map.load()
    try:
        return next((n for n in site_map.get_paths(host) if n.path == path), None)
    finally:
        await _close_sitemap(site_map)


async def _write_counters(db_path: str, *, sent: int = 0, received: int = 0) -> None:
    await project_settings.set_setting(db_path, "oast_counters", json.dumps({"sent": sent, "received": received}))


async def _read_counters(db_path: str) -> dict:
    raw = await project_settings.get_setting(db_path, "oast_counters", None)
    assert raw is not None, "the project DB has no oast_counters setting"
    return json.loads(raw)


class _WarningCollector(logging.Handler):
    """Collect WARNING+ records from the ScanService logger."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.records: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.WARNING and record.name.startswith("pentool.services.scan_service"):
            self.records.append((record.levelname, record.getMessage()))


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-1 — Stop persists the findings already found (SPEC §3)
# ══════════════════════════════════════════════════════════════════════════════


async def test_stop_still_persists_findings(tmp_path, monkeypatch) -> None:
    """A Stop after on_finding still writes the finding to vulnerabilities."""
    db_path = str(tmp_path / "stop.db")
    await init_db(db_path)
    api = ScannerAPI(db_path=db_path)
    finding = Finding(
        type="xss",
        name="Reflected XSS",
        url="https://example.com/search?q=1",
        severity="high",
    )
    spider = _spider_mock(SpiderResult(base_url="https://example.com", pages=["https://example.com/search?q=1"]))
    bus = EventBus()
    events: list = []
    for event_type in (FindingDiscovered, ScanFinished):
        bus.subscribe(event_type, events.append)
    service = ScanService(api, spider, bus)

    async def fake_active(**kwargs):
        on_finding = kwargs.get("on_finding")
        if on_finding is not None:
            on_finding(finding)
        service.request_stop()
        return [finding]

    api.run_active_on_requests = fake_active
    try:
        result = await service.run(
            ScanConfig(
                targets=["https://example.com"],
                db_path=db_path,
                scan_tab_uid="tab-stop",
                scan_session_id="sess-stop",
                reuse_sitemap=False,
            )
        )
        conn = sqlite3.connect(db_path)
        try:
            rows = conn.execute("SELECT type, url, scan_tab_uid FROM vulnerabilities").fetchall()
        finally:
            conn.close()
        assert [f.name for f in result] == ["Reflected XSS"], f"run() returned {result!r}"
        assert len(rows) == 1, f"Stop dropped the already-found findings: {rows!r}"
        assert rows[0][0] == "xss"
        assert rows[0][2] == "tab-stop", f"scan_tab_uid not persisted: {rows!r}"
        discovered = [e for e in events if isinstance(e, FindingDiscovered)]
        assert len(discovered) == 1, "UI/DB parity broken: expected one FindingDiscovered event"
        finished = [e for e in events if isinstance(e, ScanFinished)]
        assert finished and finished[-1].stopped_early is True
    finally:
        await api.close()


async def test_normal_finish_still_persists(tmp_path, monkeypatch) -> None:
    """A normal finish persists the finding exactly as before (regression guard)."""
    db_path = str(tmp_path / "normal.db")
    await init_db(db_path)
    api = ScannerAPI(db_path=db_path)
    finding = Finding(
        type="sqli",
        name="SQL injection",
        url="https://example.com/item?id=1",
        severity="high",
    )
    spider = _spider_mock(SpiderResult(base_url="https://example.com", pages=["https://example.com/item?id=1"]))
    bus = EventBus()
    events: list = []
    for event_type in (FindingDiscovered, ScanFinished):
        bus.subscribe(event_type, events.append)
    service = ScanService(api, spider, bus)

    async def fake_active(**kwargs):
        on_finding = kwargs.get("on_finding")
        if on_finding is not None:
            on_finding(finding)
        return [finding]

    api.run_active_on_requests = fake_active
    try:
        result = await service.run(
            ScanConfig(
                targets=["https://example.com"],
                db_path=db_path,
                scan_tab_uid="tab-normal",
                scan_session_id="sess-normal",
                reuse_sitemap=False,
            )
        )
        conn = sqlite3.connect(db_path)
        try:
            rows = conn.execute("SELECT type, scan_tab_uid FROM vulnerabilities").fetchall()
        finally:
            conn.close()
        assert [f.name for f in result] == ["SQL injection"]
        assert len(rows) == 1, f"a normal finish did not persist the finding: {rows!r}"
        assert rows[0][1] == "tab-normal"
        finished = [e for e in events if isinstance(e, ScanFinished)]
        assert finished and finished[-1].stopped_early is False
    finally:
        await api.close()


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-2 — SiteMap keeps query variants (SPEC §4)
# ══════════════════════════════════════════════════════════════════════════════


async def test_sitemap_keeps_query_variants(tmp_path) -> None:
    """Query variants are stored uniquely in order and survive save/load."""
    db_path = str(tmp_path / "queries.db")
    await init_db(db_path)
    site_map = SiteMap(db_path=db_path)
    try:
        site_map.add_request(_req("https://h/search?id=1&x=2"))
        site_map.add_request(_req("https://h/search?id=2"))
        site_map.add_request(_req("https://h/search?id=1&x=2"))
        node = next((n for n in site_map.get_paths("h") if n.path == "/search"), None)
        assert node is not None, "the /search node was not created"
        assert node.queries == ["id=1&x=2", "id=2"], f"query variants lost: {getattr(node, 'queries', 'MISSING')!r}"
        await site_map.save()

        loaded_map = SiteMap(db_path=db_path)
        try:
            await loaded_map.load()
            loaded = next((n for n in loaded_map.get_paths("h") if n.path == "/search"), None)
            assert loaded is not None, "the /search node did not survive save/load"
            assert loaded.queries == ["id=1&x=2", "id=2"], (
                f"query variants did not survive save/load: {getattr(loaded, 'queries', 'MISSING')!r}"
            )
        finally:
            await _close_sitemap(loaded_map)
    finally:
        await _close_sitemap(site_map)


async def test_sitemap_query_cap_and_length(tmp_path) -> None:
    """At most 20 query variants per path; a query longer than 512 chars is skipped."""
    db_path = str(tmp_path / "cap.db")
    await init_db(db_path)
    site_map = SiteMap(db_path=db_path)
    try:
        for index in range(25):
            site_map.add_request(_req(f"https://h/search?i={index}"))
        node = next((n for n in site_map.get_paths("h") if n.path == "/search"), None)
        assert node is not None
        queries = getattr(node, "queries", None)
        assert queries == [f"i={index}" for index in range(20)], (
            f"expected the first 20 query variants, got {queries!r}"
        )

        long_query = "a" * 600
        site_map.add_request(_req(f"https://h/long?q={long_query}"))
        long_node = next((n for n in site_map.get_paths("h") if n.path == "/long"), None)
        assert long_node is not None, "the base path of a long-query URL must still be recorded"
        assert long_node.queries == [], f"an over-long query must be skipped: {long_node.queries!r}"
    finally:
        await _close_sitemap(site_map)


async def test_old_site_map_db_migrates(tmp_path) -> None:
    """An old site_map table gains queries/form_fields via init_db; old rows load with []."""
    db_path = str(tmp_path / "old.db")
    old_schema = """
    CREATE TABLE site_map (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        host TEXT NOT NULL,
        path TEXT NOT NULL,
        methods TEXT NOT NULL DEFAULT '[]',
        request_count INTEGER NOT NULL DEFAULT 0,
        last_seen TEXT,
        in_scope INTEGER NOT NULL DEFAULT 0,
        source TEXT NOT NULL DEFAULT '',
        first_seen TEXT,
        last_status INTEGER,
        last_size INTEGER,
        content_type TEXT NOT NULL DEFAULT '',
        last_crawled_at TEXT,
        has_form INTEGER NOT NULL DEFAULT 0
    );
    CREATE UNIQUE INDEX idx_site_map_host_path ON site_map (host, path);
    INSERT INTO site_map (host, path, methods, request_count, last_seen, first_seen)
    VALUES ('h', '/a', '["GET"]', 1, '2026-01-01T00:00:00', '2026-01-01T00:00:00');
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(old_schema)
        conn.commit()
    finally:
        conn.close()

    await init_db(db_path)
    await init_db(db_path)  # migration must be idempotent

    conn = sqlite3.connect(db_path)
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(site_map)")}
    finally:
        conn.close()
    assert "queries" in columns, f"init_db did not add the queries column: {sorted(columns)}"
    assert "form_fields" in columns, f"init_db did not add the form_fields column: {sorted(columns)}"

    site_map = SiteMap(db_path=db_path)
    try:
        await site_map.load()
        node = next((n for n in site_map.get_paths("h") if n.path == "/a"), None)
        assert node is not None, "the old /a row did not load"
        assert node.queries == [], f"an old row must load with queries=[]: {getattr(node, 'queries', 'MISSING')!r}"
        assert node.form_fields == [], (
            f"an old row must load with form_fields=[]: {getattr(node, 'form_fields', 'MISSING')!r}"
        )
    finally:
        await _close_sitemap(site_map)


async def test_sitemap_reuse_emits_query_urls(tmp_path) -> None:
    """Reusing the SiteMap emits the base URL plus one URL per stored query variant."""
    db_path = str(tmp_path / "reuse.db")
    await init_db(db_path)
    site_map = SiteMap(db_path=db_path)
    try:
        site_map.add_request(_req("https://h/search?id=1"))
        site_map.add_request(_req("https://h/search?id=2"))
        await site_map.save()
    finally:
        await _close_sitemap(site_map)

    spider = _spider_mock(crawl_raises=True)
    service = _service(spider=spider)
    config = ScanConfig(targets=["https://h"], db_path=db_path, reuse_sitemap=True)
    urls = await service._sitemap_urls_for(config, "https://h")
    assert urls == [
        "https://h/search",
        "https://h/search?id=1",
        "https://h/search?id=2",
    ], f"_sitemap_urls_for lost the query variants: {urls!r}"

    targets, _forms = await service._collect_targets(config)
    assert spider.crawl.await_count == 0, "the reuse branch must not crawl"
    assert "https://h/search?id=1" in targets, f"reuse did not emit the query URL: {targets!r}"
    assert "https://h/search?id=2" in targets, f"reuse did not emit the query URL: {targets!r}"


async def test_record_sitemap_urls_stores_query(tmp_path, monkeypatch) -> None:
    """_record_sitemap_urls persists the query variant of a recorded URL."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "record.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})
    service = _service()
    config = ScanConfig(targets=[], db_path=db_path)
    await service._record_sitemap_urls(config, ["https://h/search?id=1"], source="spider")

    node = await _node_at(db_path, "h", "/search")
    assert node is not None, "the recorded URL did not create the /search node"
    assert node.queries == ["id=1"], f"the recorded query was lost: {getattr(node, 'queries', 'MISSING')!r}"


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-3 — POST forms survive SiteMap reuse and the cached crawl (SPEC §5)
# ══════════════════════════════════════════════════════════════════════════════


def _login_form(action: str = "https://example.com/login") -> SpiderForm:
    return SpiderForm(
        action=action,
        method="POST",
        page_url=action.rsplit("/", 1)[0] + "/",
        fields=[FormField(name="user", value=""), FormField(name="pass", value="")],
    )


async def test_post_forms_survive_sitemap_reuse(tmp_path, monkeypatch) -> None:
    """A fresh crawl stores the POST form in SiteMap; reuse returns it again."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "forms.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})

    crawl_result = SpiderResult(
        base_url="https://example.com",
        pages=["https://example.com/home"],
        forms=[_login_form()],
    )
    spider = _spider_mock(crawl_result)
    service = _service(spider=spider)
    config = ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=False)
    _targets, _forms = await service._collect_targets(config)

    node = await _node_at(db_path, "example.com", "/login")
    assert node is not None, "the fresh crawl did not record the POST form action path in SiteMap"
    assert "POST" in node.methods, f"the form path was stored as GET only: {sorted(node.methods)}"
    assert node.has_form is True, "has_form was not set for the recorded form"
    form_fields = getattr(node, "form_fields", None)
    assert form_fields is not None and [f["name"] for f in form_fields] == ["user", "pass"], (
        f"form_fields were not stored in SiteMap: {form_fields!r}"
    )
    for field in form_fields:
        assert {"name", "type", "value"} <= set(field)

    reuse_spider = _spider_mock(crawl_raises=True)
    reuse_service = _service(spider=reuse_spider)
    reuse_config = ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=True)
    reuse_targets, reuse_forms = await reuse_service._collect_targets(reuse_config)
    assert reuse_spider.crawl.await_count == 0, "the reuse branch must not crawl"
    assert "https://example.com/home" in reuse_targets
    matching = [f for f in reuse_forms if getattr(f, "action", "").endswith("/login")]
    assert matching, f"the reused SiteMap lost the POST form: {reuse_forms!r}"
    assert getattr(matching[0], "method", "").upper() == "POST"
    assert [field.name for field in matching[0].fields] == ["user", "pass"]


async def test_scan_sends_post_on_reuse(tmp_path, monkeypatch) -> None:
    """After a SiteMap reuse the active scan sends a POST request built from the form."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "reuse_post.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})

    crawl_result = SpiderResult(
        base_url="https://example.com",
        pages=["https://example.com/home"],
        forms=[_login_form()],
    )
    fresh_service = _service(spider=_spider_mock(crawl_result))
    fresh_config = ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=False)
    await fresh_service._collect_targets(fresh_config)

    captured: dict = {}
    reuse_service = _service(spider=_spider_mock(crawl_raises=True), scanner=_stub_scanner())
    reuse_config = ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=True)
    targets, forms = await reuse_service._collect_targets(reuse_config)

    scanner = _stub_scanner(captured=captured)
    active_service = _service(scanner=scanner)
    await active_service._run_active_scan(reuse_config, targets, {}, post_forms=forms)

    seeds = captured.get("seed_requests", [])
    post_requests = [r for r in seeds if getattr(r, "method", "").upper() == "POST"]
    assert post_requests, f"no POST request was built from the reused SiteMap forms; seeds: {seeds!r}"
    login_posts = [r for r in post_requests if str(r.url).endswith("/login")]
    assert login_posts, f"the POST request does not target /login: {post_requests!r}"
    body = login_posts[0].body
    assert "user=" in body and "pass=" in body, f"the POST body is missing the form fields: {body!r}"


async def test_cached_crawl_keeps_forms(tmp_path, monkeypatch) -> None:
    """The in-memory crawl cache branch returns the cached POST forms."""
    db_path = str(tmp_path / "cached.db")
    await init_db(db_path)
    cached_form = _login_form("https://cached.example/clogin")
    cached_result = SpiderResult(
        base_url="https://cached.example",
        pages=["https://cached.example/p"],
        forms=[cached_form],
    )
    monkeypatch.setattr(SpiderAPI, "_last_results", {"cached.example": cached_result})

    spider = _spider_mock(crawl_raises=True)
    service = _service(spider=spider)
    config = ScanConfig(targets=["https://cached.example"], db_path=db_path, reuse_sitemap=False)
    targets, forms = await service._collect_targets(config)

    assert spider.crawl.await_count == 0, "the cached branch must not crawl"
    assert "https://cached.example/p" in targets, f"cached pages were lost: {targets!r}"
    assert forms, "the cached crawl branch dropped the POST forms"
    assert any(getattr(f, "action", "").endswith("/clogin") for f in forms), f"cached form lost: {forms!r}"
    assert hasattr(SpiderAPI, "get_cached_result"), "SpiderAPI.get_cached_result is missing"
    assert SpiderAPI.get_cached_result("https://cached.example") is cached_result


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-5 — OAST last_id from the polling helper, non-blocking poll (SPEC §7)
# ══════════════════════════════════════════════════════════════════════════════


async def test_counters_received_from_engine_last_id(tmp_path, monkeypatch) -> None:
    """ScanService flushes received from ScannerAPI.last_oob_interaction_id (old 3 -> 9)."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "counters_last_id.db")
    await init_db(db_path)
    await _write_counters(db_path, sent=0, received=3)

    scanner = _stub_scanner(last_oob_interaction_id=9)
    service = _service(scanner=scanner, spider=_spider_mock(SpiderResult(base_url="https://example.com")))
    await service.run(ScanConfig(targets=["https://example.com"], db_path=db_path, resume=False))

    stored = await _read_counters(db_path)
    assert stored.get("received") == 9, f"received was not persisted from last_oob_interaction_id=9: {stored!r}"

    engine = ScanEngine(db_path=db_path)
    try:
        assert engine.last_oob_interaction_id == 0, "a fresh engine must report last_oob_interaction_id 0"
    finally:
        await engine.close()
    api = ScannerAPI(db_path=db_path)
    try:
        assert api.last_oob_interaction_id == 0, "ScannerAPI must expose last_oob_interaction_id (0 without a poll)"
    finally:
        await api.close()


async def test_counters_received_unchanged_without_poll(tmp_path, monkeypatch) -> None:
    """With last_oob_interaction_id=0 the previously stored received value stays untouched."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "counters_keep.db")
    await init_db(db_path)
    await _write_counters(db_path, sent=0, received=3)

    scanner = _stub_scanner(last_oob_interaction_id=0)
    service = _service(scanner=scanner, spider=_spider_mock(SpiderResult(base_url="https://example.com")))
    await service.run(ScanConfig(targets=["https://example.com"], db_path=db_path, resume=False))

    stored = await _read_counters(db_path)
    assert stored.get("received") == 3, f"received changed without a poll: {stored!r}"


async def test_oob_poll_does_not_block_event_loop(monkeypatch) -> None:
    """OOBHelper.check_interactions runs the blocking fetch in a worker thread."""
    import urllib.request

    helper = OOBHelper("https://collab.pentool.pro", token="a" * 32, licence_key="lic-key")

    def _blocked_urlopen(*args, **kwargs):
        raise OSError("network is forbidden in the sealed test")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked_urlopen)

    def slow_sync_poll():
        time.sleep(0.3)
        return []

    monkeypatch.setattr(helper, "_check_interactions_sync", slow_sync_poll, raising=False)

    async def _run() -> tuple[list, int]:
        task = asyncio.create_task(helper.check_interactions())
        ticks = 0
        while not task.done():
            await asyncio.sleep(0.05)
            ticks += 1
        result = await task
        return result, ticks

    result, ticks = await _run()
    assert result == []
    assert ticks >= 3, f"check_interactions blocked the event loop: only {ticks} ticker step(s) ran during the poll"


async def test_oob_poll_error_is_empty_and_keeps_counters(tmp_path, monkeypatch) -> None:
    """A failing OOB poll returns [] and leaves the stored received counter unchanged."""
    import urllib.request

    helper = OOBHelper("https://collab.pentool.pro", token="a" * 32, licence_key="lic-key")

    def _blocked_urlopen(*args, **kwargs):
        raise OSError("network is forbidden in the sealed test")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked_urlopen)

    def failing_sync_poll():
        raise RuntimeError("worker timeout")

    monkeypatch.setattr(helper, "_check_interactions_sync", failing_sync_poll, raising=False)

    result = await helper.check_interactions()
    assert result == [], f"a failing poll must return []: {result!r}"
    assert helper.last_id == 0, "a failing poll must not advance last_id"

    _patch_http(monkeypatch)
    db_path = str(tmp_path / "poll_error.db")
    await init_db(db_path)
    await _write_counters(db_path, sent=0, received=3)
    scanner = _stub_scanner(last_oob_interaction_id=0)
    service = _service(scanner=scanner, spider=_spider_mock(SpiderResult(base_url="https://example.com")))
    await service.run(ScanConfig(targets=["https://example.com"], db_path=db_path, resume=False))
    stored = await _read_counters(db_path)
    assert stored.get("received") == 3, f"a failed poll changed the received counter: {stored!r}"


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-4 — Option A scope filter (owner decision Q1: auto-scope target, fail-closed)
# ══════════════════════════════════════════════════════════════════════════════


async def test_explicit_target_auto_scoped(tmp_path, monkeypatch) -> None:
    """The explicit scan target host is auto-added to the project scope at scan start."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "autoscope.db")
    await init_db(db_path)
    logs: list[str] = []
    service = _service(
        scanner=_stub_scanner(),
        spider=_spider_mock(SpiderResult(base_url="https://target.test:8443", pages=[])),
        logs=logs,
    )
    await service.run(ScanConfig(targets=["https://target.test:8443"], db_path=db_path, reuse_sitemap=False))

    assert any("AUTO-SCOPE" in line and "target.test" in line for line in logs), (
        f"the explicit target was not auto-scoped: {logs!r}"
    )
    api = TargetAPI(db_path=db_path)
    try:
        await api.load()
        assert api.sitemap.is_in_scope("target.test") is True, "the explicit target host is not in the project scope"
        rules = api.get_scope_rules()
        assert any("target.test" in str(rule) for rule in rules), f"scope rules: {rules!r}"
    finally:
        await api.close()


async def test_out_of_scope_url_not_scanned(tmp_path, monkeypatch) -> None:
    """An out-of-scope URL is dropped by the scan and the SCOPE skip is logged."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "outscope.db")
    await init_db(db_path)
    api = TargetAPI(db_path=db_path)
    try:
        api.add_request(_req("https://target.test:8443/a"))
        api.add_request(_req("https://other.test:8443/b"))
        api.set_in_scope("target.test:8443", True)
        await api.save()
    finally:
        await api.close()

    captured: dict = {}
    logs: list[str] = []
    service = _service(
        scanner=_stub_scanner(captured=captured),
        spider=_spider_mock(crawl_raises=True),
        logs=logs,
    )
    await service.run(ScanConfig(targets=["https://target.test:8443"], db_path=db_path, reuse_sitemap=True))

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert any("target.test:8443/a" in url for url in seed_urls), f"in-scope URL not scanned: {seed_urls!r}"
    assert not any("other.test" in url for url in seed_urls), f"out-of-scope URL was scanned: {seed_urls!r}"
    assert any("SCOPE" in line and "skipped" in line for line in logs), (
        f"the out-of-scope skip was not logged: {logs!r}"
    )


def test_wildcard_scope_allows_subdomain() -> None:
    """url_in_scope: a *.example.com rule allows subdomains and the bare domain, not other hosts."""
    from pentool.utils.scope import url_in_scope

    assert url_in_scope("https://api.example.com/x", ["*.example.com"]) is True
    assert url_in_scope("https://example.com/x", ["*.example.com"]) is True
    assert url_in_scope("https://other.com/x", ["*.example.com"]) is False
    assert url_in_scope("https://api.example.com/x", []) is False, "an empty scope must fail closed"
    assert url_in_scope("/relative", ["*.example.com"]) is False


def test_port_rule_matches_port_only() -> None:
    """url_in_scope: a port rule matches only that port; a port-less rule matches the hostname."""
    from pentool.utils.scope import url_authority, url_in_scope

    host, port = url_authority("https://Example.COM:9999/x")
    assert host == "example.com"
    assert port == 9999

    assert url_in_scope("https://example.com:8080/x", ["example.com:8080"]) is True
    assert url_in_scope("https://example.com:9090/x", ["example.com:8080"]) is False
    assert url_in_scope("https://example.com:9999/x", ["example.com"]) is True
    assert url_in_scope("https://api.example.com:8080/x", ["*.example.com:8080"]) is False, (
        "a wildcard rule with a port must be rejected (skipped rule, fail-closed)"
    )


async def test_empty_scope_only_explicit_host(tmp_path, monkeypatch) -> None:
    """With an empty scope only the explicit target host is scanned; everything else is denied."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "emptyscope.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})

    crawl_result = SpiderResult(
        base_url="https://target.test",
        pages=["https://target.test/a", "https://sub.target.test/b", "https://evil.test/c"],
        forms=[_login_form("https://evil.test/login")],
    )
    captured: dict = {}
    logs: list[str] = []
    service = _service(
        scanner=_stub_scanner(captured=captured),
        spider=_spider_mock(crawl_result),
        logs=logs,
    )
    await service.run(ScanConfig(targets=["https://target.test"], db_path=db_path, reuse_sitemap=False))

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert any("target.test/a" in url for url in seed_urls), f"the in-scope page was not scanned: {seed_urls!r}"
    assert not any("evil.test" in url for url in seed_urls), f"an out-of-scope URL was scanned: {seed_urls!r}"
    assert not any("sub.target.test" in url for url in seed_urls), (
        f"a subdomain outside the empty scope was scanned: {seed_urls!r}"
    )
    assert any("AUTO-SCOPE" in line and "target.test" in line for line in logs), (
        f"the explicit target was not auto-scoped: {logs!r}"
    )
    assert any("SCOPE" in line and "skipped" in line for line in logs), (
        f"the out-of-scope skip was not logged: {logs!r}"
    )
    api = TargetAPI(db_path=db_path)
    try:
        await api.load()
        assert api.sitemap.is_in_scope("target.test") is True
    finally:
        await api.close()

    from pentool.utils.scope import url_in_scope

    assert url_in_scope("https://evil.test/c", []) is False, "an empty scope must fail closed"
    assert url_in_scope("https://sub.target.test/b", ["target.test"]) is False


# ══════════════════════════════════════════════════════════════════════════════
# PIPE-4 review regressions — fail-closed scope unavailable, crawl-level scope
# ══════════════════════════════════════════════════════════════════════════════


async def test_scope_fail_closed_when_scope_unavailable(tmp_path, monkeypatch) -> None:
    """When the Target scope DB is unavailable the scan falls back to explicit-target rules and warns."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "scope_unavailable.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})
    monkeypatch.setattr(TargetAPI, "load", AsyncMock(side_effect=RuntimeError("db locked")))

    captured: dict = {}
    logs: list[str] = []
    crawl_result = SpiderResult(
        base_url="https://target.test",
        pages=["https://target.test/a", "https://other.test/b", "https://sub.target.test/c"],
    )
    service = _service(
        scanner=_stub_scanner(captured=captured),
        spider=_spider_mock(crawl_result),
        logs=logs,
    )
    collector = _WarningCollector()
    root_logger = logging.getLogger()
    root_logger.addHandler(collector)
    try:
        await service.run(ScanConfig(targets=["https://target.test"], db_path=db_path, reuse_sitemap=False))
    finally:
        root_logger.removeHandler(collector)

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert any("target.test/a" in url for url in seed_urls), f"the explicit target page was not scanned: {seed_urls!r}"
    assert not any("other.test" in url for url in seed_urls), f"an out-of-scope host was scanned: {seed_urls!r}"
    assert not any("sub.target.test" in url for url in seed_urls), (
        f"an out-of-scope subdomain was scanned: {seed_urls!r}"
    )
    scope_warnings = [msg for _level, msg in collector.records if "scope" in msg.lower()]
    assert scope_warnings, f"scope-unavailable fallback was not logged as WARNING: {collector.records!r}; logs={logs!r}"
    assert any("SCOPE" in line and "skipped" in line for line in logs), (
        f"the out-of-scope skip was not logged: {logs!r}"
    )


async def test_crawl_keeps_wildcard_scoped_subdomain(tmp_path, monkeypatch) -> None:
    """A wildcard-scoped subdomain returned by the crawl is kept; foreign hosts are dropped."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "wildcard_crawl.db")
    await init_db(db_path)
    api = TargetAPI(db_path=db_path)
    try:
        api.set_scope_wildcards(["*.example.com"])
        api.set_in_scope("example.com", True)
        await api.save()
    finally:
        await api.close()

    monkeypatch.setattr(SpiderAPI, "_last_results", {})
    captured: dict = {}
    logs: list[str] = []
    crawl_result = SpiderResult(
        base_url="https://example.com",
        pages=["https://api.example.com/x", "https://other.test/y", "https://example.com/home"],
    )
    service = _service(
        scanner=_stub_scanner(captured=captured),
        spider=_spider_mock(crawl_result),
        logs=logs,
    )
    await service.run(ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=False))

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert "https://api.example.com/x" in seed_urls, (
        f"the wildcard-scoped subdomain was dropped by the crawl: {seed_urls!r}"
    )
    assert "https://example.com/home" in seed_urls, f"the in-scope target page was dropped: {seed_urls!r}"
    assert not any("other.test" in url for url in seed_urls), f"a foreign host slipped into seeds: {seed_urls!r}"


async def test_scope_crawl_respects_scope_and_has_no_ai_path(tmp_path, monkeypatch) -> None:
    """After the LLM cut there is no AI crawl path: crawl results are scope-filtered and ScanConfig has no AI fields."""
    import dataclasses
    import importlib.util

    from pentool.core.events import UrlCrawled
    from pentool.services import scan_service as scan_service_module

    _patch_http(monkeypatch)
    db_path = str(tmp_path / "scope_no_ai.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})

    scan_fields = {field.name for field in dataclasses.fields(ScanConfig)}
    assert "use_ai" not in scan_fields, f"ScanConfig still exposes the removed AI switch: {sorted(scan_fields)}"
    assert "on_ai_action" not in scan_fields, f"ScanConfig still exposes the removed AI callback: {sorted(scan_fields)}"
    assert importlib.util.find_spec("pentool.modules.scanner.ai_worker") is None, "AIWorker module is still shipped"
    for attr in ("AIWorker", "ensure_backend", "suggest_endpoints"):
        assert not hasattr(scan_service_module, attr), f"scan_service still exposes removed AI hook {attr}"

    crawl_result = SpiderResult(
        base_url="https://example.com",
        pages=["https://example.com/home", "https://evil.test/out"],
        forms=[_login_form("https://evil.test/login")],
    )
    spider = _spider_mock(crawl_result)
    bus = EventBus()
    events: list = []
    bus.subscribe(UrlCrawled, events.append)
    logs: list[str] = []
    captured: dict = {}
    service = ScanService(_stub_scanner(captured=captured), spider, bus, on_log=logs.append)
    await service.run(ScanConfig(targets=["https://example.com"], db_path=db_path, reuse_sitemap=False))

    crawled_bases = [
        call.args[0] if call.args else call.kwargs.get("base_url") for call in spider.crawl.await_args_list
    ]
    assert crawled_bases == ["https://example.com"], f"crawl followed an out-of-scope link: {crawled_bases!r}"
    assert not any("evil.test" in event.url for event in events), (
        f"UrlCrawled emitted for an out-of-scope link: {[e.url for e in events]!r}"
    )
    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert any("example.com/home" in url for url in seed_urls), f"the in-scope page was not scanned: {seed_urls!r}"
    assert not any("evil.test" in url for url in seed_urls), f"an out-of-scope link entered seeds: {seed_urls!r}"
    assert any("SCOPE" in line and "skipped" in line for line in logs), (
        f"the out-of-scope skip was not logged: {logs!r}"
    )
    assert not any("AI endpoint" in line or "AIWORKER" in line for line in logs), (
        f"removed AI crawl logs are still emitted: {logs!r}"
    )


async def test_legacy_cached_pages_are_scope_filtered(tmp_path, monkeypatch) -> None:
    """The legacy in-memory cache fallback drops out-of-scope cached pages."""
    _patch_http(monkeypatch)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})
    monkeypatch.setattr(SpiderAPI, "has_cached_result", MagicMock(return_value=True))
    monkeypatch.setattr(SpiderAPI, "get_cached_result", MagicMock(return_value=None))
    monkeypatch.setattr(
        SpiderAPI,
        "get_cached_pages",
        MagicMock(return_value=["https://target.test/ok", "https://evil.test/bad"]),
    )
    captured: dict = {}
    logs: list[str] = []
    spider = _spider_mock(crawl_raises=True)
    service = _service(scanner=_stub_scanner(captured=captured), spider=spider, logs=logs)
    await service.run(ScanConfig(targets=["https://target.test"], db_path="", reuse_sitemap=False))

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert "https://target.test/ok" in seed_urls, f"the in-scope cached page was dropped: {seed_urls!r}"
    assert not any("evil.test" in url for url in seed_urls), f"an out-of-scope cached page was scanned: {seed_urls!r}"
    assert spider.crawl.await_count == 0, "the legacy cached branch must not crawl"


async def test_ipv6_literal_target_scope_matches_itself(tmp_path, monkeypatch) -> None:
    """An IPv6 literal target is auto-scoped with its authority and matches its own URLs only."""
    _patch_http(monkeypatch)
    db_path = str(tmp_path / "ipv6_scope.db")
    await init_db(db_path)
    monkeypatch.setattr(SpiderAPI, "_last_results", {})
    captured: dict = {}
    logs: list[str] = []
    crawl_result = SpiderResult(
        base_url="http://[::1]:8080",
        pages=["http://[::1]:8080/page", "http://[::1]:9999/other", "http://example.com/x"],
    )
    service = _service(
        scanner=_stub_scanner(captured=captured),
        spider=_spider_mock(crawl_result),
        logs=logs,
    )
    await service.run(ScanConfig(targets=["http://[::1]:8080/"], db_path=db_path, reuse_sitemap=False))

    seed_urls = [req.url for req in captured.get("seed_requests", [])]
    assert any("[::1]:8080/page" in url for url in seed_urls), f"the IPv6 target page was not scanned: {seed_urls!r}"
    assert not any(":9999" in url for url in seed_urls), f"a different IPv6 port was scanned: {seed_urls!r}"
    assert not any("example.com" in url for url in seed_urls), f"a foreign host was scanned: {seed_urls!r}"

    from pentool.utils.scope import url_in_scope

    assert url_in_scope("http://[::1]:8080/page", ["[::1]:8080"]) is True
    assert url_in_scope("http://[::1]:9999/other", ["[::1]:8080"]) is False
