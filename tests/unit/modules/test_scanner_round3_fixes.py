"""PRO scanner round-3 fixes (after3 bench, 2026-12-24/25):

- SSRF indicator ignores signatures that are just the payload reflected in the
  response (and file:// content inclusion owned by the LFI check);
- SSRF Local Fetch requires a distinctive internal-page marker not present on
  the baseline plus a real differential (docs/SPA length deltas never fire);
  SSRF seed carrying an internal URL is verified against an external control;
- time-based blind skips loaded targets (baseline > 1.5s), aborts when the live
  baseline is slow, and requires two consistent delayed samples;
- RCE strips reflected payload echoes and ignores output signatures already
  present on the baseline page;
- broken_auth skips login/auth endpoints and needs protected-resource evidence
  for cookie-authenticated requests;
- SQLi gets a clean neutral baseline when the seed itself carries a payload
  (VAmPI /books/v1/<title>) and a login-bypass phase (Juice JSON login);
- budget defaults 200000/100000/30000 keyed by URL prefix bucket, and generic
  path points are not created for directory URLs ending with '/'.
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck
from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck
from pentool.modules.scanner.checks.rce import RCECheck, _check_rce_response
from pentool.modules.scanner.checks.sqli import SQLiCheck
from pentool.modules.scanner.checks.ssrf import SSRFCheck
from pentool.modules.scanner.engine import ScanEngine, _RequestBudget, _target_key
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


# ── SSRF indicator: reflected payload echo is not a finding ────────────────────


def test_ssrf_indicator_ignores_reflected_metadata_url() -> None:
    check = SSRFCheck()
    payload = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
    req = _req("http://dvwa/vulnerabilities/xss_r/?name=test")
    point = InjectionPoint(kind="get", name="name", original_value="test")
    baseline = "<html><body><form>Name: <input name='name'></form></body></html>"
    reflected = f"<html><body><form>Name: <input name='name' value='{payload}'></form>Hello {payload}</body></html>"
    resp = ParsedResponse(200, "OK", {"content-type": "text/html"}, reflected)
    assert check._indicator_finding(req, req, point, payload, resp, baseline) is None


def test_ssrf_indicator_still_flags_real_metadata_response() -> None:
    check = SSRFCheck()
    payload = "http://169.254.169.254/latest/meta-data/"
    req = _req("http://target/ssrf?url=http://example.com")
    point = InjectionPoint(kind="get", name="url", original_value="http://example.com")
    baseline = "<html><body>fetch proxy</body></html>"
    body = '<html><body>"accountId": "123456789012" ami-id local-ipv4</body></html>'
    resp = ParsedResponse(200, "OK", {"content-type": "text/html"}, body)
    finding = check._indicator_finding(req, req, point, payload, resp, baseline)
    assert finding is not None and finding.type == "ssrf"


def test_ssrf_indicator_ignores_file_inclusion_and_baseline_signatures() -> None:
    check = SSRFCheck()
    req = _req("http://bwapp/rlfi.php?language=test")
    point = InjectionPoint(kind="get", name="language", original_value="test")
    baseline = "<html><body>include page</body></html>"
    # LFI content inclusion via file:// is owned by the LFI check, not SSRF.
    lfi_body = (
        "<html><body>root:x:0:0:root:/root:/bin/bash\ndaemon:x:1:1:daemon:/usr/sbin:/usr/sbin/nologin</body></html>"
    )
    assert (
        check._indicator_finding(
            req, req, point, "file:///etc/passwd", ParsedResponse(200, "OK", {}, lfi_body), baseline
        )
        is None
    )
    # A signature that is already on the (different) baseline page is not new evidence.
    base_docs = '<html><body>docs mention "ami-id" as an example</body></html>'
    resp_docs = '<html><body>docs mention "ami-id" as an example, plus more text</body></html>'
    assert (
        check._indicator_finding(
            req, req, point, "http://example.com/", ParsedResponse(200, "OK", {}, resp_docs), base_docs
        )
        is None
    )


# ── SSRF Local Fetch: marker mandatory, docs/SPA deltas rejected ───────────────


@pytest.mark.asyncio
async def test_ssrf_local_fetch_rejects_docs_page_length_delta_without_marker() -> None:
    baseline = "<html><body><form action='/instructions.php'><input name='doc'></form></body></html>"
    docs_page = (
        "<html><head><title>PHP Documentation</title></head><body>"
        + "<p>See localhost, 127.0.0.1 and phpinfo() examples in the manual.</p>" * 40
        + "</body></html>"
    )

    class DocsClient:
        async def send(self, request):
            url = request.url or ""
            if "169.254.169.254" in url or "127.0.0.1" in url or "localhost" in url:
                return ParsedResponse(200, "OK", {"content-type": "text/html"}, docs_page)
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, baseline)

    req = _req("http://dvwa/instructions.php?doc=http://example.com")
    point = InjectionPoint(kind="get", name="doc", original_value="http://example.com")
    findings = await SSRFCheck().scan(req, None, DocsClient(), point=point, mutator=RequestMutator())
    assert findings == [], "a docs page delta without a distinctive internal marker must not be local fetch"


@pytest.mark.asyncio
async def test_ssrf_seed_internal_url_checked_against_external_control() -> None:
    fetched = "<!DOCTYPE html><html><head><title>bWAPP</title></head><body><h1>Welcome to bWAPP</h1></body></html>"

    class SeedClient:
        async def send(self, request):
            url = request.url or ""
            if "example.invalid" in url:
                return ParsedResponse(
                    200, "OK", {"content-type": "text/html"}, "<html><body>Error: cannot load URL</body></html>"
                )
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, fetched)

    req = _req("http://bwapp/ssrf.php?url=http%3A%2F%2F127.0.0.1%3A80%2F&form=submit")
    point = InjectionPoint(kind="get", name="url", original_value="http://127.0.0.1:80/")
    findings = await SSRFCheck().scan(req, None, SeedClient(), point=point, mutator=RequestMutator())
    assert any(f.type == "ssrf" and "Internal Fetch" in f.name for f in findings), findings

    # A non-URL-named param (docs `doc`) with an internal-looking value must not trigger it.
    req_doc = _req("http://dvwa/instructions.php?doc=http%3A%2F%2F169.254.169.254%2Flatest%2Fmeta-data%2F")
    point_doc = InjectionPoint(kind="get", name="doc", original_value="http://169.254.169.254/latest/meta-data/")

    class DocClient:
        async def send(self, request):
            url = request.url or ""
            if "example.invalid" in url:
                return ParsedResponse(
                    200, "OK", {"content-type": "text/html"}, "<html><body>default docs</body></html>"
                )
            return ParsedResponse(
                200, "OK", {"content-type": "text/html"}, "<html><body>other docs page huge</body></html>"
            )

    doc_findings = await SSRFCheck().scan(req_doc, None, DocClient(), point=point_doc, mutator=RequestMutator())
    assert not any("Internal Fetch" in f.name for f in doc_findings)


# ── Time-based: loaded targets skipped / inconsistent repeats rejected ─────────


@pytest.mark.asyncio
async def test_time_blind_skips_loaded_target_without_sending_payloads(monkeypatch) -> None:
    import pentool.modules.scanner.checks.base_phased as base_phased

    class Client:
        def __init__(self):
            self.calls = 0

        async def send(self, request):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "ok")

    client = Client()
    it = iter([0.0, 3.0, 0.0, 3.1, 0.0, 3.05])
    monkeypatch.setattr(base_phased, "time", type("T", (), {"monotonic": staticmethod(lambda: next(it))})())
    req = _req("http://dvwa/vulnerabilities/fi/?page=test")
    point = InjectionPoint(kind="get", name="page", original_value="test")
    hit = await RCECheck()._time_blind_hit(
        req,
        point,
        RequestMutator(),
        client,
        threshold_extra=3.5,
        threshold_min=4.8,
        payload_batches=[("", ["; sleep 5"])],
        waf_variants=lambda p: [],
    )
    assert hit is None
    assert client.calls == 3, "only the 3 baseline samples may be sent on a loaded target"


# ── RCE: reflected payload echo / baseline output is not RCE ───────────────────


def test_rce_echo_and_baseline_output_are_not_findings() -> None:
    payload = "& type C:\\Windows\\System32\\drivers\\etc\\hosts"
    echo_page = f"<html><body><p>You searched for {payload}</p></body></html>"
    assert _check_rce_response(payload, echo_page) is None
    # Real command output still matches.
    assert (
        _check_rce_response(";id", "<html><body>uid=33(www-data) gid=33(www-data)</body></html>") == "id command output"
    )


@pytest.mark.asyncio
async def test_rce_scan_ignores_output_signature_present_in_baseline() -> None:
    body = "<html><body>example uid=0(root) gid=0(root) text</body></html>"

    class SameClient:
        async def send(self, request):
            return ParsedResponse(200, "OK", {}, body)

    req = _req("http://target/page?id=1")
    point = InjectionPoint(kind="get", name="id", original_value="1")
    findings = await RCECheck().scan(req, None, SameClient(), point=point, mutator=RequestMutator())
    assert findings == []


# ── broken_auth: login endpoints skipped, cookie legacy disabled ───────────────


@pytest.mark.asyncio
async def test_broken_auth_skips_login_endpoints_and_cookie_only_legacy() -> None:
    body = '{"message": "ok", "data": "' + "x" * 80 + '"}'

    class UsefulClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, body)

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {"content-type": "application/json"}, body)

    check = BrokenAuthCheck()
    login_req = _req("http://v/users/v1/login", headers={"Authorization": "Bearer x"})
    assert await check.scan(login_req, None, UsefulClient()) == []

    # DVWA/bWAPP-like cookie-auth pages: identical 200 page is not a finding.
    page = "<html><body><h1>Admin</h1><input type='hidden' name='csrf' value='{csrf}'></body></html>"

    class SamePageClient:
        async def get(self, url, headers=None, **kwargs):
            token = "csrf-value-bbb" if any(k.lower() == "cookie" for k in (headers or {})) else "csrf-value-zzz"
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, page.replace("{csrf}", token))

    for url in ("http://dvwa/vulnerabilities/api/", "http://bwapp/admin/"):
        cookie_req = _req(url, headers={"Cookie": "PHPSESSID=abc; security=low"})
        assert await check.scan(cookie_req, None, SamePageClient()) == [], url


# ── SQLi: baseline-error seed (books) + login bypass (Juice JSON) ──────────────


@pytest.mark.asyncio
async def test_sqli_detects_path_injection_when_seed_already_errors() -> None:
    error_body = '{"message":"(sqlite3.OperationalError) unrecognized token: \\"\'\\""}'

    class BooksClient:
        async def send(self, request):
            url = request.url or ""
            if "pentool1" in url:
                return ParsedResponse(
                    404, "Not Found", {"content-type": "application/json"}, '{"message":"Book not found"}'
                )
            if "%27" in url or "'" in url:
                return ParsedResponse(500, "Error", {"content-type": "application/json"}, error_body)
            return ParsedResponse(
                404, "Not Found", {"content-type": "application/json"}, '{"message":"Book not found"}'
            )

    req = _req("http://v/books/v1/bookTitle1%27")
    point = InjectionPoint(kind="path", name="path[2]", original_value="bookTitle1'", path_start=10, path_end=22)
    findings = await SQLiCheck().scan(req, None, BooksClient(), point=point, mutator=RequestMutator())
    assert any(f.type == "sqli" for f in findings), findings


@pytest.mark.asyncio
async def test_sqli_login_bypass_on_json_login() -> None:
    token = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIiwicm9sZSI6ImFkbWluIn0.c2lnbmF0dXJl"  # pragma: allowlist secret
    ok_body = '{"authentication":{"token":"' + token + '","bid":1}}'
    fail_body = '{"error":"Invalid email or password"}'

    class LoginClient:
        async def send(self, request):
            try:
                data = json.loads(request.body or "{}")
            except ValueError:
                data = {}
            email = str(data.get("email", ""))
            # Mirrors Juice Shop: a comment (`--`) truncates the password check,
            # so only the comment-bypass payloads authenticate; plain boolean
            # probes still fail the password check (401 both ways).
            if "--" in email:
                return ParsedResponse(200, "OK", {"content-type": "application/json"}, ok_body)
            return ParsedResponse(401, "Unauthorized", {"content-type": "application/json"}, fail_body)

    req = _req(
        "http://juice/rest/user/login",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"email":"admin@juice-sh.op\'--","password":"x"}',
    )
    email_point = InjectionPoint(kind="json", name="email", original_value="", json_path="email")
    findings = await SQLiCheck().scan(req, None, LoginClient(), point=email_point, mutator=RequestMutator())
    assert any("Login Bypass" in f.name for f in findings), findings

    # Password point: the seed email already authenticates, so the broken-quote
    # control also succeeds -> not attributable to the password injection.
    pw_point = InjectionPoint(kind="json", name="password", original_value="x", json_path="password")
    pw_findings = await SQLiCheck().scan(req, None, LoginClient(), point=pw_point, mutator=RequestMutator())
    assert not any("Login Bypass" in f.name for f in pw_findings)


# ── Budget: defaults, URL-prefix buckets, directory path points skipped ────────


def test_budget_defaults_prefix_bucket_and_directory_paths() -> None:
    engine = ScanEngine(db_path=":memory:")
    assert (engine._max_requests, engine._max_requests_per_target, engine._max_requests_per_check) == (
        200000,
        100000,
        30000,
    )
    assert (
        _target_key(_req("http://127.0.0.1:8080/vulnerabilities/sqli/?id=1")) == "http://127.0.0.1:8080/vulnerabilities"
    )
    assert _target_key(_req("http://127.0.0.1:3001/rest/user/login")) == "http://127.0.0.1:3001/rest"
    assert _target_key(_req("http://127.0.0.1:18088/users/v1/name1")) == "http://127.0.0.1:18088/users"
    assert _target_key(_req("http://127.0.0.1:8082/")) == "http://127.0.0.1:8082/"
    # Directory URLs no longer produce generic path points (after3: 27k 404s from /vulnerabilities/ai/).
    mutator = RequestMutator()
    assert [p for p in mutator.extract_points(_req("http://dvwa/vulnerabilities/ai/")) if p.kind == "path"] == []
    assert [p for p in mutator.extract_points(_req("http://v/users/v1/")) if p.kind == "path"] == []
    assert [p.name for p in mutator.extract_points(_req("http://v/users/v1/name1%27")) if p.kind == "path"] == [
        "path[2]"
    ]


@pytest.mark.asyncio
async def test_per_target_budget_uses_url_prefix_buckets() -> None:
    class CountingClient:
        def __init__(self) -> None:
            self.calls = 0

        async def send(self, request):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "ok")

        async def get(self, url, headers=None):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "ok")

        async def post(self, url, body="", headers=None):
            self.calls += 1
            return ParsedResponse(200, "OK", {}, "ok")

    class ChattyCheck(BaseCheck):
        name = "chatty_stub"
        description = "stub"
        severity = "low"
        passive = False
        uses_scan_pipeline = True
        uses_analyze_api = False

        async def scan(self, request, response, http_client, **kwargs):
            for _ in range(20):
                await http_client.get(request.url)
            return []

    client = CountingClient()
    budget = _RequestBudget(1000, 5, 0)
    assert budget.try_consume("http://h/a", "x") and budget.try_consume("http://h/b", "x")
    budget = _RequestBudget(1000, 5, 0)  # fresh: verify per-prefix caps are independent
    for _ in range(5):
        assert budget.try_consume("http://127.0.0.1:8080/vulnerabilities", "sqli")
    assert not budget.try_consume("http://127.0.0.1:8080/vulnerabilities", "sqli")
    assert not budget.try_consume("http://127.0.0.1:8080/vulnerabilities", "xss")
    assert budget.try_consume("http://127.0.0.1:8080/rest", "sqli")
    assert budget.exhausted is False

    engine = ScanEngine(
        db_path=":memory:",
        http_client=client,
        max_requests=1000,
        max_requests_per_target=5,
        max_requests_per_check=0,
    )
    engine.register_check(ChattyCheck())
    await engine.run_active_on_requests(
        seed_requests=[_req("http://target/a/page1"), _req("http://target/b/page2")],
        check_names=["chatty_stub"],
    )
    # 5 per prefix bucket (a and b) + 1 engine fingerprint probe.
    assert client.calls <= 11, f"per-prefix budget ignored: {client.calls}"
