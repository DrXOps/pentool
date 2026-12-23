"""Sealed acceptance tests for DEFECT-OAST-COLLAB: collaborator token flow, Sent/Received
counters, OAST interaction findings and removal of the rejected rooms leftovers.

SPEC: pentool/develop/specs/DEFECT-OAST-COLLAB.md (§4-§7, §10.1).

PRO-gated at module level (skips on a core-only checkout). Offline: the worker HTTP
boundary is never contacted (urllib/OastClient are forbidden or stubbed), the token cache
is a temporary file via PENTOOL_OAST_CACHE, and project settings live in a temp SQLite DB.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import os
import stat
import time
from pathlib import Path

import pytest

pytest.importorskip("pentool.modules.scanner.oob")
pytest.importorskip("pentool.modules.scanner.engine")

from pentool.modules.scanner.base import Finding  # noqa: E402
from pentool.modules.scanner.checks.ssrf import SSRFCheck  # noqa: E402
from pentool.modules.scanner.engine import ScanEngine  # noqa: E402
from pentool.modules.scanner.oob import OOBHelper  # noqa: E402

from pentool.core.config import Config  # noqa: E402
from pentool.core.db_schema import init_db  # noqa: E402
from pentool.core.event_bus import EventBus  # noqa: E402
from pentool.core.license import LicenseInfo  # noqa: E402
from pentool.services import project_settings  # noqa: E402
from pentool.services.scan_service import ScanConfig, ScanService  # noqa: E402
from pentool.utils.parser import ParsedRequest, ParsedResponse  # noqa: E402

DEFAULT_OAST_BASE = "https://collab.pentool.pro"


# ── Helpers: offline boundaries, cache file, config/licence patches ───────────


def _forbid_network(monkeypatch) -> None:
    """Fail loudly if any code path tries a real HTTP call."""
    import urllib.request

    def _blocked(*args, **kwargs):
        raise AssertionError("unexpected network call in a sealed offline test")

    monkeypatch.setattr(urllib.request, "urlopen", _blocked)


def _forbid_oast_client(monkeypatch) -> None:
    """Fail loudly if OastClient is constructed on a path that must use the cache only."""
    from pentool.services.oast import client as client_module

    class _ForbiddenClient:
        def __init__(self, *args, **kwargs):
            raise AssertionError("OastClient must not be constructed on the cached-token path")

    monkeypatch.setattr(client_module, "OastClient", _ForbiddenClient)


def _write_cache(
    cache_path: Path,
    licence_key: str,
    *,
    token: str = "b" * 32,
    base: str = DEFAULT_OAST_BASE,
    fetched_at: float | None = None,
) -> dict:
    """Write the documented oast_cache.json format directly (no production import)."""
    data = {
        "licence_hash": hashlib.sha256(licence_key.encode()).hexdigest()[:16],
        "token": token,
        "url": f"{base}/api/collab/oast/c/{token}",
        "base": base,
        "fetched_at": time.time() if fetched_at is None else fetched_at,
    }
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(data), encoding="utf-8")
    return data


def _patch_config(monkeypatch, cfg: Config) -> None:
    """Point get_oob_helper (and the SSRF check) at the given Config instance."""
    import pentool.core.config as config_module

    monkeypatch.setattr(config_module, "get_config", lambda: cfg)
    for module_name in ("pentool.modules.scanner.oob", "pentool.modules.scanner.checks.ssrf"):
        try:
            module = importlib.import_module(module_name)
        except Exception:  # noqa: BLE001 - optional module may be absent
            continue
        if hasattr(module, "get_config"):
            monkeypatch.setattr(module, "get_config", lambda: cfg)


def _patch_license(monkeypatch, licence_key: str) -> None:
    """Pin the session licence (with a licence_key) wherever it is read from."""
    import pentool.core.license as license_module

    licence = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"], license_key=licence_key)
    monkeypatch.setattr(license_module, "get_session_license", lambda: licence)
    for module_name in (
        "pentool.modules.scanner.oob",
        "pentool.services.oast.token_store",
    ):
        try:
            module = importlib.import_module(module_name)
        except Exception:  # noqa: BLE001 - token_store does not exist before the fix
            continue
        if hasattr(module, "get_session_license"):
            monkeypatch.setattr(module, "get_session_license", lambda: licence)


def _oast_enabled_config(**overrides) -> Config:
    fields = {"oast_enabled": True, "collaborator_url": "", "db_path": ""}
    fields.update(overrides)
    return Config(**fields)


class _FakeHTTPClient:
    """Offline HTTP transport for the Scanner engine (answers 200 to everything)."""

    def __init__(self) -> None:
        self.calls = 0

    async def send(self, req):
        self.calls += 1
        return ParsedResponse(status=200, reason="OK", headers={}, body="<html>ok</html>")

    async def get(self, url, headers=None):
        self.calls += 1
        return ParsedResponse(status=200, reason="OK", headers={}, body="<html>ok</html>")

    async def post(self, url, body="", headers=None):
        self.calls += 1
        return ParsedResponse(status=200, reason="OK", headers={}, body="<html>ok</html>")


def _seed_request() -> ParsedRequest:
    return ParsedRequest(method="GET", url="http://oast-target.test/", headers={}, body="")


# ══════════════════════════════════════════════════════════════════════════════
# D1 — token flow: cache, get_oob_helper, SSRF check (SPEC §4)
# ══════════════════════════════════════════════════════════════════════════════


def test_token_store_roundtrip_and_ttl(tmp_path, monkeypatch) -> None:
    """ensure_token caches the token (0600), reuses it within TTL, refetches on expiry/force and invalidates on 401."""
    import pentool.services.oast.token_store as token_store

    from pentool.services.oast import client as client_module
    from pentool.services.oast.client import OastError

    key = "lic-key-1"
    _forbid_network(monkeypatch)
    _patch_license(monkeypatch, key)
    cache_path = tmp_path / "oast" / "oast_cache.json"
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))
    monkeypatch.delenv("PENTOOL_OAST_ENDPOINT", raising=False)

    calls: list[str] = []
    state = {"fail": False}

    class _FakeOastClient:
        def __init__(self, licence_key, endpoint=None, *args, **kwargs):
            self.licence_key = licence_key
            self.endpoint = (endpoint or DEFAULT_OAST_BASE).rstrip("/")

        def fetch_token(self):
            calls.append(self.licence_key)
            if state["fail"]:
                raise OastError(401, "unauthorized")
            token = f"{len(calls):032x}"
            return {"token": token, "url": f"{self.endpoint}/api/collab/oast/c/{token}"}

    if hasattr(token_store, "OastClient"):
        monkeypatch.setattr(token_store, "OastClient", _FakeOastClient)
    monkeypatch.setattr(client_module, "OastClient", _FakeOastClient)

    first = token_store.ensure_token(key)
    assert first is not None, "ensure_token returned None for a working stub client"
    assert first.token == f"{1:032x}"
    assert first.url == f"{DEFAULT_OAST_BASE}/api/collab/oast/c/{first.token}"
    assert first.base == DEFAULT_OAST_BASE
    assert len(calls) == 1, "the first ensure_token must fetch the token once"

    assert cache_path.is_file(), "ensure_token did not write the cache file"
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert data["licence_hash"] == hashlib.sha256(key.encode()).hexdigest()[:16]
    assert data["token"] == first.token
    assert data["url"] == first.url
    assert data["base"] == DEFAULT_OAST_BASE
    assert isinstance(data["fetched_at"], (int, float))
    assert abs(time.time() - float(data["fetched_at"])) < 300
    if os.name == "posix":
        assert stat.S_IMODE(cache_path.stat().st_mode) == 0o600, "the token cache file must be 0600"
        assert stat.S_IMODE(cache_path.parent.stat().st_mode) == 0o700, "the cache directory must be 0700"

    second = token_store.ensure_token(key)
    assert second is not None and second.token == first.token
    assert len(calls) == 1, "a second ensure_token within the TTL must not call the network"

    cached = token_store.read_cache()
    assert cached is not None and cached.token == first.token
    _patch_license(monkeypatch, "other-licence-key")
    assert token_store.read_cache() is None, "a cache entry with a foreign licence_hash must be ignored"
    _patch_license(monkeypatch, key)

    data["fetched_at"] = time.time() - 90_000
    cache_path.write_text(json.dumps(data), encoding="utf-8")
    refreshed = token_store.ensure_token(key)
    assert refreshed is not None and refreshed.token != first.token, "an expired entry must be refetched"
    assert len(calls) == 2

    forced = token_store.ensure_token(key, force=True)
    assert forced is not None and forced.token != refreshed.token, "force=True must refetch"
    assert len(calls) == 3

    state["fail"] = True
    failed = token_store.ensure_token(key, force=True)
    assert failed is None, "a 401 from the worker must return None"
    assert len(calls) == 4
    assert not cache_path.exists(), "a 401 must invalidate the cached token"


def test_get_oob_helper_uses_cached_token(tmp_path, monkeypatch) -> None:
    """With oast_enabled and a valid cache the helper is enabled and builds the path URL."""
    from pentool.modules.scanner import oob as oob_module

    key = "lic-key-2"
    token = "c" * 32
    _patch_license(monkeypatch, key)
    _forbid_network(monkeypatch)
    _forbid_oast_client(monkeypatch)
    cache_path = tmp_path / "oast" / "oast_cache.json"
    _write_cache(cache_path, key, token=token, base=DEFAULT_OAST_BASE)
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))
    _patch_config(monkeypatch, _oast_enabled_config())

    helper = oob_module.get_oob_helper()
    assert helper.enabled is True, "get_oob_helper must enable OOB from the cached token"
    assert helper.is_configured() is True
    expected_capture = f"{DEFAULT_OAST_BASE}/api/collab/oast/c/{token}"
    assert helper.get_url() == expected_capture
    assert helper.get_url("ssrf") == f"{expected_capture}?p=ssrf"

    custom_base = "https://oast.example.test"
    _write_cache(cache_path, key, token=token, base=custom_base)
    custom = oob_module.get_oob_helper()
    assert custom.enabled is True
    assert custom.get_url("ssrf") == f"{custom_base}/api/collab/oast/c/{token}?p=ssrf", (
        "the cached base must be used for the capture URL"
    )


def test_get_oob_helper_off_without_cache_or_flag(tmp_path, monkeypatch) -> None:
    """No cache (or the checkbox off) keeps the helper disabled without errors."""
    from pentool.modules.scanner import oob as oob_module

    key = "lic-key-3"
    _patch_license(monkeypatch, key)
    _forbid_network(monkeypatch)
    _forbid_oast_client(monkeypatch)
    missing_cache = tmp_path / "missing" / "oast_cache.json"
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(missing_cache))

    _patch_config(monkeypatch, _oast_enabled_config())
    without_cache = oob_module.get_oob_helper()
    assert without_cache.enabled is False, "without a cache the OOB helper must stay disabled"
    assert without_cache.is_configured() is False

    cache_path = tmp_path / "valid" / "oast_cache.json"
    _write_cache(cache_path, key)
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))
    _patch_config(monkeypatch, _oast_enabled_config(oast_enabled=False))
    flag_off = oob_module.get_oob_helper()
    assert flag_off.enabled is False, "with oast_enabled=False the cache must not enable the helper"


def test_get_oob_helper_manual_override_wins(tmp_path, monkeypatch) -> None:
    """A manual collaborator_url always wins over the checkbox/cache (subdomain mode)."""
    from pentool.modules.scanner import oob as oob_module

    key = "lic-key-4"
    token = "d" * 32
    _patch_license(monkeypatch, key)
    _forbid_network(monkeypatch)
    _forbid_oast_client(monkeypatch)
    cache_path = tmp_path / "oast" / "oast_cache.json"
    _write_cache(cache_path, key, token=token)
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))

    for oast_enabled in (False, True):
        _patch_config(
            monkeypatch, _oast_enabled_config(collaborator_url="http://interact.sh", oast_enabled=oast_enabled)
        )
        helper = oob_module.get_oob_helper()
        assert helper.enabled is True, "a manual collaborator_url must enable the helper"
        url = helper.get_url("ssrf")
        assert "interact.sh" in url, f"manual override not used: {url!r}"
        assert "/api/collab/oast/c/" not in url, f"the cached token path leaked into manual mode: {url!r}"
        assert token not in url, "the manual override must not use the cached token"


async def test_ssrf_check_inserts_oast_url(tmp_path, monkeypatch) -> None:
    """The SSRF check sends the OAST path URL as a payload when the helper is enabled."""
    key = "lic-key-5"
    token = "e" * 32
    _patch_license(monkeypatch, key)
    _forbid_network(monkeypatch)
    _forbid_oast_client(monkeypatch)
    cache_path = tmp_path / "oast" / "oast_cache.json"
    _write_cache(cache_path, key, token=token, base=DEFAULT_OAST_BASE)
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))
    _patch_config(monkeypatch, _oast_enabled_config())

    sent_urls: list[str] = []

    class _CleanResponse:
        body = "clean"
        text = None
        content = None
        status = 200
        reason = "OK"
        headers = {}

    async def fake_send(request):
        sent_urls.append(request.url)
        return _CleanResponse()

    client = type("_Client", (), {"send": staticmethod(fake_send)})()
    check = SSRFCheck()
    request = ParsedRequest(method="GET", url="https://example.test/?url=http://internal", headers={}, body="")
    findings = await check.scan(request, None, http_client=client)
    assert findings == [], "the clean response must not produce SSRF findings"

    expected_capture = f"{DEFAULT_OAST_BASE}/api/collab/oast/c/{token}"
    assert any(expected_capture in url for url in sent_urls), (
        f"the SSRF check did not send the OAST capture URL (sent {len(sent_urls)} requests)"
    )
    assert any(f"{expected_capture}?p=ssrf" in url for url in sent_urls), "the SSRF payload must carry the ssrf prefix"


# ══════════════════════════════════════════════════════════════════════════════
# D2 — Sent / Received counters in the project DB (SPEC §5)
# ══════════════════════════════════════════════════════════════════════════════


async def test_counters_flush_and_read(tmp_path) -> None:
    """bump_sent/take_pending_sent and flush/read keep the monotonic oast_counters JSON."""
    import pentool.services.oast.counters as counters

    db_path = str(tmp_path / "counters.db")
    await init_db(db_path)

    assert await counters.read(db_path) == (0, 0), "a fresh project must read (0, 0)"

    counters.take_pending_sent()  # drain anything accumulated earlier in the process
    counters.bump_sent()
    counters.bump_sent()
    counters.bump_sent("sent")
    assert counters.take_pending_sent() == 3
    assert counters.take_pending_sent() == 0, "take_pending_sent must reset the accumulator"

    assert await counters.flush(db_path, sent_add=3, received=7) == (3, 7)
    assert await counters.read(db_path) == (3, 7)
    raw = await project_settings.get_setting(db_path, "oast_counters", None)
    assert raw is not None
    stored = json.loads(raw)
    assert stored == {"sent": 3, "received": 7}

    assert await counters.flush(db_path, sent_add=2, received=5) == (5, 7), "received must not decrease"
    assert await counters.read(db_path) == (5, 7)

    await project_settings.set_setting(db_path, "oast_counters", "{broken json")
    assert await counters.read(db_path) == (0, 0), "a corrupt JSON value must read as (0, 0)"
    assert await counters.flush(db_path, sent_add=1, received=4) == (1, 4)
    assert await counters.read(db_path) == (1, 4), "flush must rewrite a valid JSON after corruption"

    counters.take_pending_sent()
    counters.bump_sent()
    counters.bump_sent()
    assert await counters.flush(db_path, received=6) == (3, 6), "flush must drain the pending sent count"


async def test_scan_flush_persists_counters(tmp_path, monkeypatch) -> None:
    """ScanService.run writes oast_counters after save_findings (sent from pending, received=last_id)."""
    from unittest.mock import AsyncMock, Mock

    import pentool.services.oast.counters as counters
    from pentool.api.scanner_api import ScannerAPI
    from pentool.modules.scanner import oob as oob_module

    import pentool.services.scan_service as scan_service_module
    from pentool.api.spider_api import SpiderAPI
    from pentool.modules.spider import SpiderResult

    db_path = str(tmp_path / "scan_counters.db")
    await init_db(db_path)

    class _StubOOB:
        last_id = 7

    stub_oob = _StubOOB()
    monkeypatch.setattr(oob_module, "get_oob_helper", lambda: stub_oob)
    if hasattr(scan_service_module, "get_oob_helper"):
        monkeypatch.setattr(scan_service_module, "get_oob_helper", lambda: stub_oob)

    counters.take_pending_sent()
    counters.bump_sent()
    counters.bump_sent()

    api = ScannerAPI(db_path=db_path)
    api.run_active_on_requests = AsyncMock(return_value=[])
    api.save_findings = AsyncMock(return_value=None)
    api.configure_engine = Mock(return_value=None)
    api.get_findings = Mock(return_value=[])
    spider_api = Mock(spec=SpiderAPI)
    spider_api.crawl = AsyncMock(return_value=SpiderResult(base_url="https://example.test", pages=[], auth_headers={}))
    service = ScanService(api, spider_api, EventBus())
    try:
        config = ScanConfig(targets=["https://example.test"], check_names=[], db_path=db_path, resume=False)
        await service.run(config)
        api.save_findings.assert_awaited_once()
        raw = await project_settings.get_setting(db_path, "oast_counters", None)
        assert raw is not None, "ScanService.run did not persist oast_counters after save_findings"
        stored = json.loads(raw)
        assert stored.get("sent", 0) >= 2, f"sent was not flushed from the pending accumulator: {stored!r}"
        assert stored.get("received", 0) >= 7, f"received was not persisted from oob.last_id: {stored!r}"
    finally:
        await api.close()


async def test_collab_screen_persists_received(tmp_path, monkeypatch) -> None:
    """The Collab tab poll persists received=last_id into the project DB."""
    from textual.app import App, ComposeResult

    from pentool.tui.screens.collab import screen as collab_screen_module
    from pentool.tui.screens.collab.screen import CollabScreen

    key = "lic-1"
    token = "t" * 32
    _patch_license(monkeypatch, key)
    _forbid_network(monkeypatch)
    cache_path = tmp_path / "oast" / "oast_cache.json"
    _write_cache(cache_path, key, token=token, base=DEFAULT_OAST_BASE)
    monkeypatch.setenv("PENTOOL_OAST_CACHE", str(cache_path))
    _patch_config(monkeypatch, _oast_enabled_config())

    db_path = str(tmp_path / "collab.db")
    await init_db(db_path)

    class _FakeClient:
        def fetch_token(self):
            return {"token": token, "url": f"{DEFAULT_OAST_BASE}/api/collab/oast/c/{token}"}

        def fetch_interactions(self, since: int = 0):
            return {
                "items": [
                    {
                        "id": 9,
                        "ts": 1_700_000_000,
                        "method": "GET",
                        "path": "/api/collab/oast/c/" + token,
                        "query": "p=ssrf",
                        "ip": "203.0.113.7",
                        "ua": "curl/8.4.0",
                    }
                ],
                "last_id": 9,
            }

    monkeypatch.setattr(CollabScreen, "_oast_enabled", lambda _self: True)
    monkeypatch.setattr(CollabScreen, "_licence_key", lambda _self: key)
    monkeypatch.setattr(CollabScreen, "_get_db_path", lambda _self: db_path)
    monkeypatch.setattr(collab_screen_module, "_build_client", lambda _key: _FakeClient())

    class _Host(App[None]):
        def compose(self) -> ComposeResult:
            yield CollabScreen(id="screen-collab")

    app = _Host()
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        await pilot.pause()
        screen = app.query_one("#screen-collab", CollabScreen)
        screen.display = True
        await screen._poll()

        raw = None
        stored: dict = {}
        for _ in range(120):
            await pilot.pause()
            raw = await project_settings.get_setting(db_path, "oast_counters", None)
            if raw:
                try:
                    stored = json.loads(raw)
                except ValueError:
                    stored = {}
                if stored.get("received", 0) >= 9:
                    break
        assert raw is not None, "the Collab poll did not persist oast_counters with received=last_id"
        assert stored.get("received", 0) >= 9, f"received was not persisted from last_id=9: {stored!r}"
        assert str(screen.query_one("#collab-received").render()) == "Received: 9"


# ══════════════════════════════════════════════════════════════════════════════
# D3 — OAST interaction findings (SPEC §6)
# ══════════════════════════════════════════════════════════════════════════════


def test_oast_interactions_to_findings() -> None:
    """OOBHelper.to_findings maps interactions to Findings and dedupes by interaction id."""
    token = "f" * 32
    helper = OOBHelper(DEFAULT_OAST_BASE, token=token, licence_key="lic-key-6")
    assert helper.can_poll() is True, "a token helper with a licence key must be pollable"
    assert isinstance(helper.last_id, int)

    rce_item = {
        "id": 5,
        "method": "GET",
        "path": "/cb",
        "query": "p=rce&x=1",
        "ip": "1.2.3.4",
        "ua": "curl/8.4.0",
    }
    first = helper.to_findings([rce_item, dict(rce_item)])
    assert len(first) == 1, f"duplicate interaction ids must yield one finding: {len(first)}"
    finding = first[0]
    assert finding.type == "oast"
    assert finding.severity == "high", "the rce prefix must map to HIGH"
    assert finding.parameter == "rce", f"parameter must carry the prefix: {finding.parameter!r}"
    assert DEFAULT_OAST_BASE in finding.url and token in finding.url
    evidence = finding.evidence
    for part in ("id=5", "method=GET", "path=/cb", "p=rce", "1.2.3.4", "curl/8.4.0"):
        assert part in evidence, f"evidence is missing {part!r}: {evidence!r}"

    assert helper.to_findings([rce_item]) == [], "an already-seen interaction id must not repeat"

    ssrf_item = {
        "id": 6,
        "method": "POST",
        "path": "/cb2",
        "query": "p=ssrf",
        "ip": "5.6.7.8",
        "ua": "wget",
    }
    second = helper.to_findings([ssrf_item])
    assert len(second) == 1
    assert second[0].severity == "medium", "the ssrf prefix must map to MEDIUM"
    assert second[0].parameter == "ssrf"

    manual = OOBHelper("http://interact.sh", token=None, licence_key="lic-key-6")
    assert manual.can_poll() is False, "a manual subdomain helper without a token must not poll"


async def test_engine_polls_and_emits_oast_findings(tmp_path, monkeypatch) -> None:
    """run_active_on_requests polls interactions once at the end and emits the OAST findings."""
    import pentool.modules.scanner.engine as engine_module
    import pentool.modules.scanner.oob as oob_module

    db_path = str(tmp_path / "engine_oast.db")
    await init_db(db_path)

    raw_items = [
        {"id": 5, "method": "GET", "path": "/cb", "query": "p=rce&x=1", "ip": "1.2.3.4", "ua": "curl"},
        {"id": 6, "method": "POST", "path": "/cb2", "query": "p=ssrf", "ip": "5.6.7.8", "ua": "wget"},
        {"id": 6, "method": "POST", "path": "/cb2", "query": "p=ssrf", "ip": "5.6.7.8", "ua": "wget"},
    ]

    class _StubOOB:
        def __init__(self) -> None:
            self.calls = 0
            self.last_id = 0
            self.seen: set = set()
            self.can_poll_value = True

        def can_poll(self) -> bool:
            return self.can_poll_value

        async def check_interactions(self):
            self.calls += 1
            self.last_id = 6
            return list(raw_items)

        def to_findings(self, items):
            found = []
            for item in items:
                if item["id"] in self.seen:
                    continue
                self.seen.add(item["id"])
                query = str(item["query"])
                prefix = query.split("p=", 1)[1].split("&", 1)[0] if "p=" in query else ""
                found.append(
                    Finding(
                        type="oast",
                        name=f"OAST interaction: {item['method']} {item['path']}",
                        url=f"{DEFAULT_OAST_BASE}/api/collab/oast/c/{'a' * 32}",
                        severity="high" if prefix == "rce" else "medium",
                        parameter=prefix,
                        payload=query,
                        evidence=f"id={item['id']} method={item['method']} path={item['path']}",
                    )
                )
            return found

    stub_oob = _StubOOB()
    monkeypatch.setattr(oob_module, "get_oob_helper", lambda: stub_oob)
    if hasattr(engine_module, "get_oob_helper"):
        monkeypatch.setattr(engine_module, "get_oob_helper", lambda: stub_oob)

    engine = ScanEngine(db_path=db_path, http_client=_FakeHTTPClient())
    collected: list[Finding] = []
    try:
        result = await engine.run_active_on_requests(
            seed_requests=[_seed_request()],
            check_names=[],
            on_finding=collected.append,
            resume=False,
        )
    finally:
        await engine.close()

    assert stub_oob.calls == 1, f"the final OOB interaction poll was called {stub_oob.calls} times, expected 1"
    oast_findings = [f for f in result if f.type == "oast"]
    assert len(oast_findings) == 2, f"expected two OAST findings, got {len(oast_findings)}"
    assert {f.parameter for f in oast_findings} == {"rce", "ssrf"}
    assert {f.severity for f in oast_findings} == {"high", "medium"}
    assert len(collected) == 2, f"on_finding received {len(collected)} OAST findings"
    assert all(f.type == "oast" for f in collected)


async def test_engine_skips_poll_on_stop_or_manual(tmp_path, monkeypatch) -> None:
    """A stopped scan or a manual override helper (token=None) does not poll interactions."""
    import pentool.modules.scanner.engine as engine_module
    import pentool.modules.scanner.oob as oob_module

    db_path = str(tmp_path / "engine_oast_skip.db")
    await init_db(db_path)

    class _StubOOB:
        def __init__(self) -> None:
            self.calls = 0
            self.last_id = 0
            self.can_poll_value = True

        def can_poll(self) -> bool:
            return self.can_poll_value

        async def check_interactions(self):
            self.calls += 1
            return []

        def to_findings(self, items):
            return []

    stub_oob = _StubOOB()
    monkeypatch.setattr(oob_module, "get_oob_helper", lambda: stub_oob)
    if hasattr(engine_module, "get_oob_helper"):
        monkeypatch.setattr(engine_module, "get_oob_helper", lambda: stub_oob)

    stopped_engine = ScanEngine(db_path=db_path, http_client=_FakeHTTPClient())
    stopped_engine._stop_requested = True
    try:
        await stopped_engine.run_active_on_requests(seed_requests=[], check_names=[], resume=False)
    finally:
        await stopped_engine.close()
    assert stub_oob.calls == 0, "a stopped scan must not poll OOB interactions"

    stub_oob.can_poll_value = False
    manual_engine = ScanEngine(db_path=db_path, http_client=_FakeHTTPClient())
    try:
        await manual_engine.run_active_on_requests(seed_requests=[_seed_request()], check_names=[], resume=False)
    finally:
        await manual_engine.close()
    assert stub_oob.calls == 0, "a helper that cannot poll (manual override) must not poll"


# ══════════════════════════════════════════════════════════════════════════════
# D4 — rooms leftovers removed; OAST gated by scanner_pro (SPEC §7)
# ══════════════════════════════════════════════════════════════════════════════


def test_team_collab_feature_is_gone() -> None:
    """team_collab, FEATURE_COLLAB, the collab service and its layer entry are gone."""
    from pentool.core import features

    assert "team_collab" not in features.FEATURES, "team_collab is still in the feature catalogue"
    assert not hasattr(features, "FEATURE_COLLAB"), "FEATURE_COLLAB is still exported by core.features"
    assert importlib.util.find_spec("pentool.services.collab") is None, "the rooms collab service still exists"
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("pentool.services.collab")

    check_layers = Path(__file__).resolve().parents[2] / "tools" / "check_layers.py"
    assert check_layers.is_file()
    text = check_layers.read_text(encoding="utf-8")
    assert "services.collab" not in text, "tools/check_layers.py still references the removed rooms service"


def test_oast_gate_is_scanner_pro() -> None:
    """Both OAST MCP tools stay gated on scanner_pro (not team_collab)."""
    from pentool.mcp.handlers import oast_tools

    pro_features = oast_tools.PRO_FEATURES
    assert pro_features["oast_token"] == "scanner_pro"
    assert pro_features["oast_interactions"] == "scanner_pro"
    assert "team_collab" not in set(pro_features.values()), "an OAST tool is still gated on team_collab"

    harness = Path(__file__).resolve().parents[1] / "integration" / "oast_worker_harness.cjs"
    if harness.is_file():
        assert "scanner_pro" in harness.read_text(encoding="utf-8"), (
            "the worker OAST harness no longer documents the scanner_pro gate"
        )
