"""After8 final fixes:

- broken_auth probe resilience: a transient probe failure ("Server disconnected"
  under concurrent load) used to leave orig_status=0, so the HTTP-verb-override
  phase reported "changed response: 200" on DVWA xss_s (after8 residual). The
  check now retries a failed probe once, aborts the task when the baseline probe
  is still failed/inconclusive, and skips failed stripped/bypass/verb probes;
  genuine verb-override bypasses (orig 401 -> override 200) still report.
- release defaults: ScanEngine defaults are early_stop_cap=12, payload_order=
  "prior", ml_triage_mode="enforce", dedup_tasks=True (covered in
  test_scanner_ml_phase1.py::test_engine_release_defaults).
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck
from pentool.utils.parser import ParsedRequest, ParsedResponse


@pytest.fixture(autouse=True)
def _pro_license():
    from pentool.core.license import LicenseInfo, refresh_session_license

    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    refresh_session_license(pro)
    yield
    refresh_session_license(None)


AUTH_PAGE = (
    "<html><head><title>Vulnerability: Stored XSS :: DVWA</title></head>"
    "<body><h1>Guestbook</h1><p>" + ("entry " * 30) + "</p></body></html>"
)
LOGIN_PAGE = "<html><head><title>Login :: DVWA</title></head><body><form>login</form></body></html>"


def _xss_s_req() -> ParsedRequest:
    return ParsedRequest(
        method="POST",
        url="http://dvwa/vulnerabilities/xss_s/",
        headers={"Cookie": "PHPSESSID=abc; security=low", "Content-Type": "application/x-www-form-urlencoded"},
        body="txtName=test&btnSign=Sign+Guestbook&mtxMessage=test",
    )


@pytest.mark.asyncio
async def test_broken_auth_orig_probe_failure_produces_no_verb_override_finding() -> None:
    class DeadClient:
        def __init__(self) -> None:
            self.calls = 0

        async def send(self, request):
            self.calls += 1
            raise RuntimeError("Server disconnected")

        async def get(self, url, headers=None, **kwargs):
            self.calls += 1
            raise RuntimeError("Server disconnected")

        async def post(self, url, body="", headers=None, **kwargs):
            self.calls += 1
            raise RuntimeError("Server disconnected")

    client = DeadClient()
    findings = await BrokenAuthCheck().scan(_xss_s_req(), None, client)
    assert findings == [], "failed baseline probe must not produce a verb-override/other finding"
    assert client.calls == 2, "orig probe is retried exactly once before aborting the task"


@pytest.mark.asyncio
async def test_broken_auth_orig_probe_retries_transient_failure() -> None:
    class FlakyClient:
        def __init__(self) -> None:
            self.calls = 0
            self.fail_once = True

        async def send(self, request):
            self.calls += 1
            if self.fail_once:
                self.fail_once = False
                raise RuntimeError("Server disconnected")
            has_cookie = any(k.lower() == "cookie" for k in (request.headers or {}))
            if has_cookie:
                return ParsedResponse(200, "OK", {}, AUTH_PAGE, url=request.url)
            return ParsedResponse(200, "OK", {}, LOGIN_PAGE, url="http://dvwa/login.php")

    client = FlakyClient()
    findings = await BrokenAuthCheck().scan(_xss_s_req(), None, client)
    assert findings == []
    assert client.calls == 6, "orig=2 (retry), stripped=1 (login page), 3 verb-override probes"
    # No verb-override finding: orig 200 == verb probe 200 on the authenticated page.


@pytest.mark.asyncio
async def test_broken_auth_real_verb_override_still_flagged() -> None:
    override_keys = {"x-http-method-override", "x-http-method", "x-method-override"}

    class VerbClient:
        async def send(self, request):
            override = any(k.lower() in override_keys for k in (request.headers or {}))
            if override:
                body = "<html><body><h1>Admin dashboard</h1><p>" + ("panel " * 20) + "</p></body></html>"
                return ParsedResponse(200, "OK", {}, body, url=request.url)
            return ParsedResponse(401, "Unauthorized", {}, "<html><body>Unauthorized</body></html>", url=request.url)

    req = ParsedRequest(
        method="GET",
        url="http://target/protected",
        headers={"Cookie": "PHPSESSID=abc"},
        body="",
    )
    findings = await BrokenAuthCheck().scan(req, None, VerbClient())
    names = [f.name for f in findings]
    assert any("HTTP Verb Override" in name for name in names), names
