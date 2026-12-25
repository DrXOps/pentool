"""PRO scanner round-5 fixes (after5 bench, 2026-12-25):

- Time-based blind (shared PhasedActiveCheck): delayed responses that are PHP
  warning/include-error pages are rejected; confirmation needs a fast
  same-length benign control payload (sleep seconds zeroed), two fresh fast
  baseline samples and TWO repeated slow payload sends consistent with the
  first — kills the DVWA fi 13.09s include/session-lock false positive;
- broken_auth: probes go out as ParsedRequest with `skip_extra_headers=True`
  through async-send clients (so the shared HTTPClient extra_headers cookie is
  not re-injected into stripped/bypass/override probes); a stripped response
  with the same <title> page identity as the authenticated page is never a
  bypass even if the body differs by state (guestbook entries);
- mutator: generic string path points are skipped for server-side page/script
  extensions (.php/.phtml/.asp/.aspx/.jsp/.html/.htm/.xhtml/.yml/.yaml/.xml/
  .css/.js/.txt) so traversal payloads no longer leak into URL paths (DVWA
  after5: 12,152 × 404). (Phase 2 extended the gate to static file extensions
  .md/.bak/.pyc/.gg/... — see test_scanner_phase2_fixes.py; VAmPI
  /users/v1/<name> extensionless path points are kept.)
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.checks.base_phased import PhasedActiveCheck
from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck
from pentool.modules.scanner.mutator import InjectionPoint, RequestMutator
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


# ── Time-based: PHP error page / benign-control stall rejection ────────────────


class _TimeCheck(PhasedActiveCheck):
    name = "time_stub"
    description = "stub for _time_blind_hit tests"
    severity = "high"
    passive = False

    async def analyze(self, *a, **k):
        return None


class _DelayClient:
    def __init__(self, body: str = "ok") -> None:
        self.calls = 0
        self.body = body

    async def send(self, request):
        self.calls += 1
        return ParsedResponse(200, "OK", {}, self.body)


@pytest.mark.asyncio
async def test_time_blind_rejects_php_include_warning_delayed_response(monkeypatch) -> None:
    import pentool.modules.scanner.checks.base_phased as base_phased

    warning_body = (
        "<br /><b>Warning</b>: include(): Failed opening '%0a$\\x73...' for inclusion "
        "(include_path='.:') in <b>/var/www/html/vulnerabilities/fi/index.php</b> on line 36"
    )
    client = _DelayClient(body=warning_body)
    stamps = [0.0, 0.01, 0.0, 0.02, 0.0, 0.01, 10.0, 23.09]  # baseline x3 then payload 13.09s
    it = iter(stamps)
    monkeypatch.setattr(base_phased, "time", type("T", (), {"monotonic": staticmethod(lambda: next(it))})())
    req = _req("http://dvwa/vulnerabilities/fi/?page=test")
    point = InjectionPoint(kind="get", name="page", original_value="test")
    hit = await _TimeCheck()._time_blind_hit(
        req,
        point,
        RequestMutator(),
        client,
        threshold_extra=3.5,
        threshold_min=4.8,
        payload_batches=[("", ["%0a$'\\x73\\x6c\\x65\\x65\\x70'%205"])],
        waf_variants=lambda p: [],
    )
    assert hit is None
    assert client.calls == 4, "delayed PHP warning response must be rejected before confirmation requests"


@pytest.mark.asyncio
async def test_time_blind_rejects_when_benign_control_also_delayed(monkeypatch) -> None:
    import pentool.modules.scanner.checks.base_phased as base_phased

    client = _DelayClient(body="<html><body>ok</body></html>")
    # baseline small; payload 5s; same-length control ALSO stalls 13s; fresh fast; repeats 5s.
    stamps = [
        0.0,
        0.01,
        0.0,
        0.02,
        0.0,
        0.01,
        10.0,
        15.0,
        16.0,
        29.0,
        30.0,
        30.01,
        32.0,
        32.02,
        40.0,
        45.0,
        50.0,
        55.0,
    ]
    it = iter(stamps)
    monkeypatch.setattr(base_phased, "time", type("T", (), {"monotonic": staticmethod(lambda: next(it))})())
    req = _req("http://target/page?cmd=test")
    point = InjectionPoint(kind="get", name="cmd", original_value="test")
    hit = await _TimeCheck()._time_blind_hit(
        req,
        point,
        RequestMutator(),
        client,
        threshold_extra=3.5,
        threshold_min=4.8,
        payload_batches=[("", ["; sleep 5"])],
        waf_variants=lambda p: [],
    )
    assert hit is None, "a page that stalls on the same-length benign control must not report time-based injection"


# ── broken_auth: skip_extra_headers probes + page-identity guard ───────────────


@pytest.mark.asyncio
async def test_broken_auth_probes_set_skip_extra_headers_and_treat_login_as_protected() -> None:
    auth_page = (
        "<html><head><title>Vulnerability: Stored XSS :: DVWA</title></head>"
        "<body><h1>Guestbook</h1><p>" + ("entry " * 30) + "</p></body></html>"
    )
    login_page = (
        "<html><head><title>Login :: DVWA</title></head><body><form action='login.php'>"
        "<input name='username'><input type='password' name='password'></form></body></html>"
    )

    class SharedCookieClient:
        """Mimics HTTPClient extra_headers: re-injects the session cookie unless the
        request opts out with skip_extra_headers=True."""

        def __init__(self) -> None:
            self.seen: list = []

        async def send(self, request):
            self.seen.append(request)
            skip = bool(getattr(request, "skip_extra_headers", False))
            has_cookie = any(k.lower() == "cookie" for k in (request.headers or {}))
            if has_cookie or not skip:
                return ParsedResponse(200, "OK", {}, auth_page, url=request.url)
            return ParsedResponse(200, "OK", {}, login_page, url="http://dvwa/login.php")

    client = SharedCookieClient()
    req = _req(
        "http://dvwa/vulnerabilities/xss_s/",
        method="POST",
        headers={"Cookie": "PHPSESSID=abc; security=low", "Content-Type": "application/x-www-form-urlencoded"},
        body="txtName=test&mtxMessage=test",
    )
    assert await BrokenAuthCheck().scan(req, None, client) == []
    assert client.seen, "check did not send any probe"
    stripped_req = client.seen[1]
    assert getattr(stripped_req, "skip_extra_headers", False) is True, "stripped probe must opt out of extra_headers"
    assert not any(k.lower() == "cookie" for k in stripped_req.headers), "stripped probe still carries Cookie"


@pytest.mark.asyncio
async def test_broken_auth_same_title_state_delta_is_not_a_bypass() -> None:
    page_a = (
        "<html><head><title>DVWA - Stored XSS</title></head><body><h1>Guestbook</h1>"
        "<p>first entry</p>" + ("<p>filler content here</p>" * 20) + "</body></html>"
    )
    page_b = (
        "<html><head><title>DVWA - Stored XSS</title></head><body><h1>Guestbook</h1>"
        "<p>second entry</p>" + ("<p>filler content here</p>" * 60) + "</body></html>"
    )

    class Client:
        def __init__(self) -> None:
            self.calls = 0

        async def get(self, url, headers=None, **kwargs):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, page_a if self.calls == 1 else page_b, url=url)

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    req = _req("http://dvwa/vulnerabilities/xss_s/", headers={"Cookie": "PHPSESSID=abc; security=low"})
    # Same page identity (<title>) with a large body/state delta: not an auth bypass.
    assert await BrokenAuthCheck().scan(req, None, Client()) == []


# ── Mutator: page/script extensions are not generic path parameters ───────────


def test_page_extension_segments_are_not_generic_path_points() -> None:
    mutator = RequestMutator()
    for url in (
        "http://dvwa/index.php",
        "http://dvwa/setup.php",
        "http://dvwa/phpinfo.php",
        "http://dvwa/vulnerabilities/authbypass/change_user_details.php",
        "http://dvwa/vulnerabilities/bac/log_viewer.php",
        "http://dvwa/compose.yml",
        "http://dvwa/docs/readme.html",
        "http://dvwa/static/app.js",
    ):
        pts = [p for p in mutator.extract_points(_req(url)) if p.kind == "path"]
        assert pts == [], f"{url} must not produce a generic path point (got {pts})"

    # Extensionless parameter-like segments keep their points; static file
    # extensions (.md/.bak/...) are skipped by the Phase 2 static-ext gate.
    vampi = [p for p in mutator.extract_points(_req("http://v/users/v1/name1%27")) if p.kind == "path"]
    assert [p.name for p in vampi] == ["path[2]"]
    for static_url in (
        "http://shop/ftp/package.json.bak%2500.md",
        "http://shop/ftp/acquisitions.md",
        "http://shop/ftp/encrypt.pyc",
        "http://shop/ftp/eastere.gg",
    ):
        assert [p for p in mutator.extract_points(_req(static_url)) if p.kind == "path"] == [], static_url
