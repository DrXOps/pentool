"""PRO scanner round-4 fixes (after4 bench, 2026-12-24/25):

- SSRF indicator strips any scheme-URL token from the response body, so metadata
  URLs reflected in stored/POST guestbook output (DVWA xss_s txtName/mtxMessage)
  never match AWS/GCP path signatures; genuine metadata text still matches;
- XSS rejects reflections that sit only inside PHP warning/include-error text
  (DVWA fi `include(): Failed opening ''-payload-'' for inclusion`);
- broken_auth treats a stripped response that ends on a login page (final URL
  after redirects) as protected, and requires real evidence (protected signal,
  status change or substantial content change) instead of flagging small
  state deltas between authenticated POST responses (DVWA upload/xss_s);
- SQLi path seed whose original value carries a quote (`path[2]`, bookTitle1')
  uses the neutral control baseline and still detects a DB error.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck
from pentool.modules.scanner.checks.sqli import SQLiCheck
from pentool.modules.scanner.checks.ssrf import SSRFCheck
from pentool.modules.scanner.checks.xss import XSSCheck, _make_marker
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


# ── SSRF indicator: stored/reflected URL echo in POST body ─────────────────────


def test_ssrf_indicator_strips_stored_metadata_url_echo() -> None:
    check = SSRFCheck()
    payload = "http://169.254.169.254/latest/meta-data/"
    req = _req("http://dvwa/vulnerabilities/xss_s/", method="POST")
    point = InjectionPoint(kind="post", name="mtxMessage", original_value="test")
    baseline = "<html><body><div class='guestbook'><p>Name: test</p></div></body></html>"
    # Guestbook already stores an earlier metadata payload URL (raw/HTML and
    # percent-encoded forms); the current payload is also echoed on the page.
    body = (
        "<html><body><div class='guestbook'>"
        '<p>Name: <a href="http://169.254.169.254/latest/meta-data/iam/security-credentials/">x</a></p>'
        "<p>url=http%3A%2F%2F169.254.169.254%2Flatest%2Fmeta-data%2Fiam%2Fsecurity-credentials%2F</p>"
        f"<p>Message: {payload}</p>"
        "</div></body></html>"
    )
    resp = ParsedResponse(200, "OK", {"content-type": "text/html"}, body, url=req.url)
    assert check._indicator_finding(req, req, point, payload, resp, baseline) is None


def test_ssrf_indicator_keeps_metadata_text_without_urls() -> None:
    check = SSRFCheck()
    payload = "http://169.254.169.254/latest/meta-data/"
    req = _req("http://target/ssrf?url=http://example.com")
    point = InjectionPoint(kind="get", name="url", original_value="http://example.com")
    baseline = "<html><body>proxy form</body></html>"
    body = '<html><body>"accountId": "123456789012"\nami-id\nlocal-ipv4</body></html>'
    resp = ParsedResponse(200, "OK", {"content-type": "text/html"}, body, url=req.url)
    finding = check._indicator_finding(req, req, point, payload, resp, baseline)
    assert finding is not None and finding.type == "ssrf"


# ── XSS: PHP include-warning reflection is not XSS ─────────────────────────────


@pytest.mark.asyncio
async def test_xss_rejects_php_include_warning_reflection() -> None:
    check = XSSCheck()
    marker, payload = _make_marker("<img src=x onerror=alert(1)>")
    plain_payload = f"'-alert('{marker}')-'"
    req = _req("http://dvwa/vulnerabilities/fi/?page=test")
    point = InjectionPoint(kind="get", name="page", original_value="test")
    php_warning_body = (
        "<!DOCTYPE html><html><body>"
        "<b>Warning</b>: include(): Failed opening "
        f"''{plain_payload}'' for inclusion (include_path='.:') in "
        "<b>/var/www/html/vulnerabilities/fi/index.php</b> on line <b>36</b>"
        "</body></html>"
    )
    resp_warn = ParsedResponse(200, "OK", {"content-type": "text/html"}, php_warning_body, url=req.url)
    assert await check.analyze(req, req, point, plain_payload, resp_warn) is None

    ok_body = f"<html><body><pre>Hello {marker}</pre></body></html>"
    resp_ok = ParsedResponse(200, "OK", {"content-type": "text/html"}, ok_body, url=req.url)
    assert await check.analyze(req, req, point, payload, resp_ok) is not None


# ── broken_auth: login redirect / state delta are not bypasses ─────────────────


@pytest.mark.asyncio
async def test_broken_auth_treats_login_redirect_as_protected() -> None:
    page = "<html><body><h1>Member area</h1><p>" + ("content " * 30) + "</p></body></html>"
    login_landing = "<html><body><p>welcome</p></body></html>"  # no 'login' word, but final URL is login

    class Client:
        async def get(self, url, headers=None, **kwargs):
            if any(k.lower() == "cookie" for k in (headers or {})):
                return ParsedResponse(
                    200, "OK", {"content-type": "text/html"}, page, url="http://dvwa/vulnerabilities/upload/"
                )
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, login_landing, url="http://dvwa/login.php")

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    req = _req(
        "http://dvwa/vulnerabilities/upload/",
        headers={"Cookie": "PHPSESSID=abc; security=low"},
    )
    assert await BrokenAuthCheck().scan(req, None, Client()) == []


@pytest.mark.asyncio
async def test_broken_auth_ignores_small_state_delta_between_authenticated_posts() -> None:
    base = "<html><body><h1>Guestbook</h1><p>" + ("entry " * 40) + "</p>"
    page1 = base + "<p>last: item-a</p></body></html>"
    page2 = base + "<p>last: item-b</p></body></html>"

    class Client:
        def __init__(self):
            self.calls = 0

        async def get(self, url, headers=None, **kwargs):
            return await self.post(url, headers=headers)

        async def post(self, url, body="", headers=None, **kwargs):
            self.calls += 1
            page = page1 if self.calls == 1 else page2
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, page, url=url)

    req = _req(
        "http://dvwa/vulnerabilities/xss_s/",
        method="POST",
        headers={"Cookie": "PHPSESSID=abc; security=low", "Content-Type": "application/x-www-form-urlencoded"},
        body="txtName=test&mtxMessage=test",
    )
    # Both responses are authenticated pages differing only by a small state delta.
    assert await BrokenAuthCheck().scan(req, None, Client()) == []


@pytest.mark.asyncio
async def test_broken_auth_still_flags_real_content_bypass() -> None:
    private_page = "<html><body><h1>Admin console</h1><p>" + ("secret panel data " * 35) + "</p></body></html>"
    public_page = "<html><body><h1>Public catalogue</h1><p>" + ("public items list " * 35) + "</p></body></html>"

    class Client:
        async def get(self, url, headers=None, **kwargs):
            auth = any(k.lower() in {"authorization", "x-api-key", "x-auth-token"} for k in (headers or {}))
            body = private_page if auth else public_page
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, body, url=url)

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    req = _req("http://target/private-area", headers={"Authorization": "Bearer real-token"})
    findings = await BrokenAuthCheck().scan(req, None, Client())
    assert any(f.type == "broken_auth" and "No Credentials Required" in f.name for f in findings)


# ── SQLi: path[2] quote-bearing seed uses neutral control ─────────────────────


@pytest.mark.asyncio
async def test_sqli_path_quote_seed_neutral_control_finding() -> None:
    error_body = '{"message":"(sqlite3.OperationalError) unrecognized token: \\"\'\\""}'

    class Client:
        async def send(self, request):
            url = request.url or ""
            if "pentool1" in url:
                return ParsedResponse(
                    404, "Not Found", {"content-type": "application/json"}, '{"message":"Book not found!"}'
                )
            if "%27" in url:
                return ParsedResponse(500, "Error", {"content-type": "application/json"}, error_body)
            return ParsedResponse(
                404, "Not Found", {"content-type": "application/json"}, '{"message":"Book not found!"}'
            )

    req = _req("http://v/books/v1/bookTitle1%27")
    point = InjectionPoint(kind="path", name="path[2]", original_value="bookTitle1'", path_start=10, path_end=22)
    findings = await SQLiCheck().scan(req, None, Client(), point=point, mutator=RequestMutator())
    assert any(f.type == "sqli" and f.parameter == "path[2]" for f in findings), findings


def test_ssrf_seed_internal_identical_static_page_is_not_a_finding() -> None:
    """bWAPP-like static page that is identical for internal and control URLs."""
    static_page = "<!DOCTYPE html><html><title>bWAPP - SSRF</title><body>" + ("menu " * 80) + "</body></html>"
    check = SSRFCheck()
    req = _req("http://bwapp/ssrf.php?url=http%3A%2F%2F127.0.0.1%2F")
    point = InjectionPoint(kind="get", name="url", original_value="http://127.0.0.1/")
    resp = ParsedResponse(200, "OK", {"content-type": "text/html"}, static_page, url=req.url)
    assert check._seed_internal_finding(req, point, resp, static_page) is None
