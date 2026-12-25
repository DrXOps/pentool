"""ML Phase-2 quick wins (after7/after8, 2026-12-25):

- Path-point static-extension gate: generic path-point mutations are skipped
  for static file extensions (.md/.bak/.pyc/.gg/.png/.jpg/.svg/.pdf/.zip/.json/
  .map/.woff/...) while extensionless API path parameters (VAmPI
  /users/v1/<name>, Juice /api/...) keep their point.
- Template dedup (engine task planning): one task per identical
  (scheme, host:port, method, path, point_kind, point_name, check) shape keeping the
  lexicographically first URL representative; `dedup_tasks` flag (default ON in
  release defaults; False = dry-run counters only); scan_stats exposes
  duplicate_groups / dedup_saved (actual removals) / dedup_potential_saved
  (dry-run estimate) / dedup_applied and config echo includes dedup_tasks.
  Different hosts with the same path/parameter are never collapsed (sealed contract).
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck, Finding
from pentool.modules.scanner.engine import ScanEngine
from pentool.modules.scanner.mutator import RequestMutator
from pentool.utils.parser import ParsedRequest, ParsedResponse


@pytest.fixture(autouse=True)
def _pro_license():
    from pentool.core.license import LicenseInfo, refresh_session_license

    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    refresh_session_license(pro)
    yield
    refresh_session_license(None)


def _req(url: str, method: str = "GET", headers: dict | None = None, body: str = "") -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers=headers or {}, body=body)


class _FakeClient:
    def __init__(self) -> None:
        self.sent_urls: list[str] = []

    async def send(self, request):
        self.sent_urls.append(request.url)
        return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    async def get(self, url, headers=None, **kwargs):
        self.sent_urls.append(url)
        return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    async def post(self, url, body="", headers=None, **kwargs):
        self.sent_urls.append(url)
        return ParsedResponse(200, "OK", {}, "<html>ok</html>")


# ── Path-point static-extension gate ──────────────────────────────────────────


def test_static_file_extensions_are_not_generic_path_points() -> None:
    mutator = RequestMutator()
    for url in (
        "http://shop/ftp/package.json.bak%2500.md",
        "http://shop/ftp/acquisitions.md",
        "http://shop/ftp/coupons_2013.md.bak%2500.md",
        "http://shop/ftp/incident-support.kdbx%2500.md",
        "http://shop/ftp/encrypt.pyc",
        "http://shop/ftp/eastere.gg",
        "http://cdn/assets/logo.png",
        "http://cdn/assets/photo.JPG",
        "http://cdn/assets/icon.svg",
        "http://cdn/assets/doc.pdf",
        "http://cdn/assets/archive.zip",
        "http://cdn/assets/app.js.map",
        "http://cdn/assets/font.woff2",
        "http://api/data/items.json",
    ):
        pts = [p for p in mutator.extract_points(_req(url)) if p.kind == "path"]
        assert pts == [], f"{url} must not produce a generic path point (got {pts})"


def test_extensionless_api_path_points_are_kept() -> None:
    mutator = RequestMutator()
    vampi = [p for p in mutator.extract_points(_req("http://vampi/users/v1/name1%27")) if p.kind == "path"]
    assert [p.name for p in vampi] == ["path[2]"]
    assert vampi[0].original_value == "name1'"

    juice = [p for p in mutator.extract_points(_req("http://juice/api/Users")) if p.kind == "path"]
    assert juice and juice[0].name == "path[1]" and juice[0].original_value == "Users"

    # Query-param URLs never get a generic path point; numeric/UUID path
    # segments keep their dedicated points.
    assert [p for p in mutator.extract_points(_req("http://t/search?q=abc")) if p.kind == "path"] == []
    numeric = [p for p in mutator.extract_points(_req("http://t/api/123")) if p.kind == "path"]
    assert numeric and numeric[0].name == "path:123"


# ── Template dedup ────────────────────────────────────────────────────────────


class _UrlAwareStub(BaseCheck):
    name = "stub_pipe"
    description = "pipeline stub recording tasks, finding on one URL"
    severity = "high"
    passive = False
    uses_scan_pipeline = True
    uses_analyze_api = False

    def __init__(self, hit_url: str | None = None) -> None:
        self.hit_url = hit_url
        self.seen_urls: list[str] = []

    async def scan(self, request, response, http_client, **kwargs):
        self.seen_urls.append(request.url)
        await http_client.get(request.url)
        if self.hit_url is not None and request.url == self.hit_url:
            return [
                Finding(
                    type="sqli",
                    name="SQL Injection Error-based (GET)",
                    url=request.url,
                    severity="high",
                    parameter="page",
                    evidence="[get:page] DB(mysql) error: 'SQL syntax'",
                )
            ]
        return []


def _seed_requests() -> list[ParsedRequest]:
    # Three query-value variants of the same shape (GET /fi, point get:page) +
    # one distinct shape (GET /sqli, point get:id).
    return [
        _req("http://dvwa/vulnerabilities/fi/?page=file2.php"),
        _req("http://dvwa/vulnerabilities/fi/?page=file1.php"),
        _req("http://dvwa/vulnerabilities/fi/?page=include.php"),
        _req("http://dvwa/vulnerabilities/sqli/?id=1"),
    ]


@pytest.mark.asyncio
async def test_dedup_off_is_dry_run_counters_only() -> None:
    stub = _UrlAwareStub(hit_url="http://dvwa/vulnerabilities/fi/?page=file1.php")
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), dedup_tasks=False)
    engine.register_check(stub)
    findings = await engine.run_active_on_requests(_seed_requests(), check_names=["stub_pipe"])
    stats = engine.get_scan_stats()
    assert stats["config"]["dedup_tasks"] is False
    assert stats["summary"]["tasks_total"] == 4
    assert stats["summary"]["duplicate_groups"] == 1
    assert stats["summary"]["dedup_saved"] == 0
    assert stats["summary"]["dedup_potential_saved"] == 2
    assert stats["summary"]["dedup_applied"] is False
    # All three fi variants ran (representative not collapsed), finding kept.
    fi_urls = sorted(u for u in stub.seen_urls if "/fi/" in u)
    assert fi_urls == [
        "http://dvwa/vulnerabilities/fi/?page=file1.php",
        "http://dvwa/vulnerabilities/fi/?page=file2.php",
        "http://dvwa/vulnerabilities/fi/?page=include.php",
    ]
    assert len(findings) == 1


@pytest.mark.asyncio
async def test_dedup_on_keeps_finding_producing_representative_deterministically() -> None:
    # Representative is the lexicographically first URL: page=file1.php.
    hit_url = "http://dvwa/vulnerabilities/fi/?page=file1.php"
    stub = _UrlAwareStub(hit_url=hit_url)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), dedup_tasks=True)
    engine.register_check(stub)
    findings = await engine.run_active_on_requests(_seed_requests(), check_names=["stub_pipe"])
    stats = engine.get_scan_stats()
    assert stats["config"]["dedup_tasks"] is True
    assert stats["summary"]["tasks_total"] == 2
    assert stats["summary"]["duplicate_groups"] == 1
    assert stats["summary"]["dedup_saved"] == 2
    assert stats["summary"]["dedup_potential_saved"] == 2
    assert stats["summary"]["dedup_applied"] is True
    assert sorted(stub.seen_urls) == [
        "http://dvwa/vulnerabilities/fi/?page=file1.php",
        "http://dvwa/vulnerabilities/sqli/?id=1",
    ]
    assert len(findings) == 1
    assert findings[0].url == hit_url
    assert findings[0].type == "sqli"

    # Deterministic under reversed seed order: same representative kept.
    stub2 = _UrlAwareStub(hit_url=hit_url)
    engine2 = ScanEngine(db_path=":memory:", http_client=_FakeClient(), dedup_tasks=True)
    engine2.register_check(stub2)
    findings2 = await engine2.run_active_on_requests(list(reversed(_seed_requests())), check_names=["stub_pipe"])
    assert sorted(stub2.seen_urls) == sorted(stub.seen_urls)
    assert len(findings2) == 1 and findings2[0].url == hit_url
    assert engine2.get_scan_stats()["summary"]["dedup_saved"] == 2


@pytest.mark.asyncio
async def test_dedup_never_collapses_different_hosts() -> None:
    stub = _UrlAwareStub(hit_url=None)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), dedup_tasks=True)
    engine.register_check(stub)
    await engine.run_active_on_requests(
        [_req("http://a.test/item?id=1"), _req("http://b.test/item?id=1")],
        check_names=["stub_pipe"],
    )
    stats = engine.get_scan_stats()
    assert stats["summary"]["tasks_total"] == 2
    assert stats["summary"]["duplicate_groups"] == 0
    assert stats["summary"]["dedup_saved"] == 0
    assert stats["summary"]["dedup_potential_saved"] == 0
    assert stats["summary"]["dedup_applied"] is False
    assert sorted(stub.seen_urls) == ["http://a.test/item?id=1", "http://b.test/item?id=1"]


@pytest.mark.asyncio
async def test_dedup_tasks_api_passthrough() -> None:
    from pentool.api.scanner_api import ScannerAPI

    api = ScannerAPI(db_path=":memory:")
    engine = api._get_engine()
    assert engine._dedup_tasks is True, "release default: template dedup is ON"
    api.configure_engine(dedup_tasks=False)
    assert engine._dedup_tasks is False
    api.configure_engine(dedup_tasks=True)
    engine = api._get_engine()
    assert engine._dedup_tasks is True
    api.configure_engine(dedup_tasks=False)
    assert engine._dedup_tasks is False
    api.configure_engine(payload_order="prior")  # None/absent keeps dedup flag
    assert engine._dedup_tasks is False and engine._payload_order == "prior"
