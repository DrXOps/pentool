"""PRO scanner round-2 fixes (after2 bench, 2026-12-24):

- SSRF Local Fetch differential is dynamic-token tolerant (CSRF/nonce hidden
  inputs stripped; token-only deltas never fire; real local pages do) and
  config cookies (DVWA `security`, bWAPP `security_level`, theme/lang/csrf)
  are skipped as injection points by default (opt-in inject_cookies=True);
- jwt_none and broken_auth no longer flag public endpoints (VAmPI `/`):
  jwt_none probes whether the endpoint enforces auth (unless /api-like path),
  broken_auth compares against a real baseline and needs a protected signal or
  meaningful content change, not identical 200s;
- path-point parameter names are stable (`path[<index>]`) and engine dedup
  normalizes the mutated path segment so one path yields one finding;
- engine budget defaults raised (100k/50k/20k) and budget kwargs pass through
  ScannerAPI/ScanOrchestrator.configure_engine; budget-denied inert calls are
  not reported/counted as sent requests.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck, Finding
from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck
from pentool.modules.scanner.checks.jwt_none import JWTNoneCheck, _b64_encode
from pentool.modules.scanner.checks.ssrf import SSRFCheck
from pentool.modules.scanner.engine import ScanEngine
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


def _jwt(payload: dict | None = None) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    return f"{_b64_encode(header)}.{_b64_encode(payload or {'sub': 'name1'})}.sig"


# ── SSRF: dynamic-token tolerance + cookie skip ────────────────────────────────


def test_config_cookies_are_not_injection_points_by_default() -> None:
    req = _req(
        "http://dvwa/vulnerabilities/sqli/?id=1",
        headers={"Cookie": "PHPSESSID=abc; security=low; security_level=0; lang=en; theme=dark; sid=keepme"},
    )
    default_cookies = {p.name for p in RequestMutator().extract_points(req) if p.kind == "cookie"}
    assert default_cookies == {"sid"}, default_cookies
    opt_in = {p.name for p in RequestMutator(inject_cookies=True).extract_points(req) if p.kind == "cookie"}
    assert {"PHPSESSID", "security", "security_level", "lang", "theme", "sid"} <= opt_in


@pytest.mark.asyncio
async def test_ssrf_local_fetch_ignores_csrf_token_only_delta() -> None:
    def page(token: str) -> str:
        return (
            "<html><head><title>Login :: DVWA</title></head><body>"
            '<form action="/login.php" method="post">'
            f'<input type="hidden" name="user_token" value="{token}" />'
            '<input type="text" name="username" /><input type="password" name="password" />'
            '<input type="submit" value="Login" /></form></body></html>'
        )

    baseline = page("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    mutated = page("bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")

    class TokenRotatingClient:
        async def send(self, request):
            url = request.url or ""
            if "127.0.0.1" in url or "localhost" in url:
                return ParsedResponse(200, "OK", {"content-type": "text/html"}, mutated)
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, baseline)

    check = SSRFCheck()
    req = _req("http://dvwa/login.php?url=http://example.com")
    point = InjectionPoint(kind="get", name="url", original_value="http://example.com")
    findings = await check.scan(req, None, TokenRotatingClient(), point=point, mutator=RequestMutator())
    assert findings == [], "a CSRF-token-only page delta must not be reported as SSRF"


@pytest.mark.asyncio
async def test_ssrf_local_fetch_still_flags_real_local_page() -> None:
    baseline = "<html><body><form action='/ssrf.php'><input name='url'></form></body></html>"
    local = "<!DOCTYPE html><html><head><title>Apache2 Debian Default Page</title></head><body>It works!</body></html>"

    class LocalClient:
        async def send(self, request):
            url = request.url or ""
            if "127.0.0.1" in url or "localhost" in url:
                return ParsedResponse(200, "OK", {"content-type": "text/html"}, local)
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, baseline)

    check = SSRFCheck()
    req = _req("http://bwapp/ssrf.php?url=http://example.com")
    point = InjectionPoint(kind="get", name="url", original_value="http://example.com")
    findings = await check.scan(req, None, LocalClient(), point=point, mutator=RequestMutator())
    assert findings and findings[0].type == "ssrf"
    assert "Local Fetch" in findings[0].name


# ── jwt_none / broken_auth: public endpoints are not findings ──────────────────


@pytest.mark.asyncio
async def test_jwt_none_skips_public_endpoint_and_flags_protected_one() -> None:
    public_body = '{"message": "VAmPI is up", "version": "1.1"}'

    class PublicClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, public_body)

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, public_body)

    check = JWTNoneCheck()
    token = _jwt()
    public_req = _req("http://127.0.0.1:18088/", headers={"Authorization": f"Bearer {token}"})
    assert await check.scan(public_req, None, PublicClient()) == []

    protected_body = '{"data": {"username": "name1", "email": "name1@example.com"}}'

    class ProtectedClient:
        async def get(self, url, headers=None, **kwargs):
            auth = (headers or {}).get("Authorization", "")
            if not auth:
                return ParsedResponse(401, "Unauthorized", {}, '{"message": "unauthorized"}')
            if ".none." in auth.lower():
                return ParsedResponse(200, "OK", {"content-type": "application/json"}, protected_body)
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, protected_body)

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    protected_req = _req("http://127.0.0.1:18088/users/v1/me", headers={"Authorization": f"Bearer {token}"})
    findings = await check.scan(protected_req, None, ProtectedClient())
    assert any(f.type == "jwt_none" for f in findings), "alg:none on a protected endpoint must still be flagged"


@pytest.mark.asyncio
async def test_broken_auth_skips_public_endpoint_and_flags_protected_one() -> None:
    public_body = '{"message": "VAmPI is up", "version": "1.1", "docs": "/ui"}'

    class PublicClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, public_body)

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, public_body)

    check = BrokenAuthCheck()
    public_req = _req("http://127.0.0.1:18088/", headers={"Authorization": "Bearer real-token"})
    assert await check.scan(public_req, None, PublicClient()) == []

    protected_body = '{"data": {"username": "name1", "email": "name1@example.com", "admin": false}}'

    class ProtectedClient:
        async def get(self, url, headers=None, **kwargs):
            auth = (headers or {}).get("Authorization")
            if not auth:
                return ParsedResponse(401, "Unauthorized", {}, '{"message": "unauthorized"}')
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, protected_body)

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    protected_req = _req("http://127.0.0.1:18088/users/v1/me", headers={"Authorization": "Bearer real-token"})
    findings = await check.scan(protected_req, None, ProtectedClient())
    assert any(f.type == "broken_auth" and "Token Bypass" in f.name for f in findings)


@pytest.mark.asyncio
async def test_broken_auth_csrf_token_delta_is_not_a_bypass() -> None:
    def page(token: str) -> str:
        return (
            "<html><body><h1>Admin panel</h1>"
            f'<input type="hidden" name="user_token" value="{token}" />'
            "<p>Welcome back, administrator. Here is your dashboard.</p></body></html>"
        )

    class CsrfClient:
        async def get(self, url, headers=None, **kwargs):
            has_cookie = any(k.lower() == "cookie" for k in (headers or {}))
            token = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" if has_cookie else "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, page(token))

        async def post(self, url, body="", headers=None, **kwargs):
            return await self.get(url, headers=headers)

    req = _req("http://dvwa/vulnerabilities/sqli/", headers={"Cookie": "PHPSESSID=abc; security=low"})
    findings = await BrokenAuthCheck().scan(req, None, CsrfClient())
    assert findings == [], "a CSRF-token-only delta on a public page must not be broken auth"


# ── Path-point stable parameter names + dedup key ──────────────────────────────


def test_path_point_names_are_stable_and_payload_independent() -> None:
    mutator = RequestMutator()
    p1 = [p for p in mutator.extract_points(_req("http://v/users/v1/x%27%20UNION%20SELECT%201--")) if p.kind == "path"]
    p2 = [p for p in mutator.extract_points(_req("http://v/users/v1/name1%27")) if p.kind == "path"]
    assert [p.name for p in p1] == ["path[2]"]
    assert [p.name for p in p2] == ["path[2]"]
    assert p1[0].original_value != p2[0].original_value


def test_engine_dedup_key_normalizes_mutated_path_segment() -> None:
    engine = ScanEngine(db_path=":memory:")

    def finding(url: str, parameter: str = "path[2]") -> Finding:
        return Finding(
            type="sqli",
            name="SQL Injection Error-based (PATH)",
            url=url,
            severity="high",
            parameter=parameter,
            payload="'",
            evidence="e",
            request_raw="GET /users/v1/x HTTP/1.1\r\nHost: v\r\n\r\n",
        )

    f1 = finding("http://v:18088/users/v1/%27%20UNION%20SELECT%201,2,3--")
    f2 = finding("http://v:18088/users/v1/name1%27")
    assert engine._dedup_key(f1) == engine._dedup_key(f2)
    assert engine._dedup_key(f1) != engine._dedup_key(finding("http://v:18088/books/v1/name1%27"))
    assert engine._dedup_key(f1) != engine._dedup_key(finding("http://v:18088/users/v1/name1%27", parameter="path[1]"))


# ── Budget defaults, passthrough, and real-request counting ────────────────────


def test_budget_defaults_and_facade_passthrough() -> None:
    engine = ScanEngine(db_path=":memory:")
    assert (engine._max_requests, engine._max_requests_per_target, engine._max_requests_per_check) == (
        200000,
        100000,
        30000,
    )

    from pentool.api.scanner_api import ScannerAPI

    api = ScannerAPI(db_path=":memory:")
    api.configure_engine(max_requests=1234, max_requests_per_target=567, max_requests_per_check=89)
    e = api._get_engine()
    assert (e._max_requests, e._max_requests_per_target, e._max_requests_per_check) == (1234, 567, 89)
    api.configure_engine(max_requests=0, max_requests_per_target=0, max_requests_per_check=0)
    assert (e._max_requests, e._max_requests_per_target, e._max_requests_per_check) == (0, 0, 0)
    api.configure_engine(concurrency=2)
    assert e._max_requests == 0, "omitting budget kwargs must leave the configured budget unchanged"


@pytest.mark.asyncio
async def test_budget_denied_calls_are_not_reported_as_sent() -> None:
    class CountingClient:
        def __init__(self) -> None:
            self.calls = 0

        async def send(self, request):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

        async def get(self, url, headers=None):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

        async def post(self, url, body="", headers=None):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    class ChattyCheck(BaseCheck):
        name = "chatty_stub"
        description = "stub sending many requests through the proxied client"
        severity = "low"
        passive = False
        uses_scan_pipeline = True
        uses_analyze_api = False

        async def scan(self, request, response, http_client, **kwargs):
            for _ in range(50):
                await http_client.get(request.url)
            return []

    client = CountingClient()
    reported: list[str] = []
    engine = ScanEngine(
        db_path=":memory:",
        http_client=client,
        max_requests=10,
        max_requests_per_target=0,
        max_requests_per_check=0,
    )
    engine.register_check(ChattyCheck())
    await engine.run_active_on_requests(
        seed_requests=[_req("http://target/page")],
        check_names=["chatty_stub"],
        on_request=lambda url, check, point: reported.append(url),
    )
    # 10 budgeted requests + at most 1 engine fingerprint probe outside the budget.
    assert client.calls <= 11, f"budget ignored: {client.calls} real requests"
    assert len(reported) <= 10, f"budget-denied inert calls were reported as sent: {len(reported)}"
