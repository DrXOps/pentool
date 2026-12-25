"""ML Phase-1 PRO scanner features (2026-12-25):

B1 per-task instrumentation (attempts_sent / hit_index / stop_reason / stats
   JSON + get_scan_stats()), B2 AttemptGate early-stop cap, B3 PayloadOrderer
   prior-family ordering (default off), B4 FindingTriage proof-filter
   (off|advisory|enforce; 4 noise rules with positive-proof guards, time-based
   findings never dropped).
"""

from __future__ import annotations

import json

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseActiveCheck, BaseCheck, Finding
from pentool.modules.scanner.engine import ScanEngine
from pentool.modules.scanner.payload_order import (
    family_rank,
    normalize_payload_order,
    order_payloads,
)
from pentool.modules.scanner.triage import apply_triage, classify_noise, normalize_triage_mode
from pentool.utils.parser import ParsedRequest, ParsedResponse


@pytest.fixture(autouse=True)
def _pro_license():
    from pentool.core.license import LicenseInfo, refresh_session_license

    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    refresh_session_license(pro)
    yield
    refresh_session_license(None)


def _req(
    url: str = "http://target/item?id=1", method: str = "GET", headers: dict | None = None, body: str = ""
) -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers=headers or {}, body=body)


def _finding(ftype: str, name: str, evidence: str = "", response_raw: str = "", **kw) -> Finding:
    return Finding(
        type=ftype,
        name=name,
        url=kw.pop("url", "http://target/x"),
        severity=kw.pop("severity", "medium"),
        evidence=evidence,
        response_raw=response_raw,
        **kw,
    )


class _FakeClient:
    def __init__(self) -> None:
        self.sent_urls: list[str] = []
        self.get_calls = 0

    async def send(self, request):
        self.sent_urls.append(request.url)
        # Distinct body for mutated requests so the engine's baseline diff-skip
        # does not treat every payload response as identical to the baseline.
        from urllib.parse import parse_qs, urlparse

        values = [v for vs in parse_qs(urlparse(request.url or "").query).values() for v in vs]
        body = (
            "<html>ok</html>"
            if (not values or any(v in {"test", "1", "x"} for v in values))
            else "<html>mutated</html>"
        )
        return ParsedResponse(200, "OK", {}, body)

    async def get(self, url, headers=None, **kwargs):
        self.get_calls += 1
        self.sent_urls.append(url)
        return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    async def post(self, url, body="", headers=None, **kwargs):
        self.sent_urls.append(url)
        return ParsedResponse(200, "OK", {}, "<html>ok</html>")


# ── B3: PayloadOrderer ────────────────────────────────────────────────────────


def test_payload_order_prior_families_deterministic() -> None:
    lfi = [
        "php://filter/read=convert.base64-encode/resource=index",
        "..%2f..%2fetc/passwd",
        "../../../etc/passwd",
        "/etc/passwd",
    ]
    assert order_payloads("lfi", lfi, True) == [
        "/etc/passwd",
        "../../../etc/passwd",
        "..%2f..%2fetc/passwd",
        "php://filter/read=convert.base64-encode/resource=index",
    ]
    assert order_payloads("path_traversal", lfi, "prior") == order_payloads("lfi", lfi, True)

    rce = ["`sleep 5`", "| whoami", "cat /etc/passwd", ";id", "&&id"]
    assert order_payloads("rce", rce, "on") == [";id", "&&id", "| whoami", "cat /etc/passwd", "`sleep 5`"]

    sqli = ["admin'--", "'", "' UNION SELECT NULL--", "' OR 1=1#"]
    assert order_payloads("sqli", sqli, True) == ["' OR 1=1#", "' UNION SELECT NULL--", "'", "admin'--"]

    xss = ["&#60;script&#62;alert(1)", "<script>alert(1)</script>", "javascript:alert(1)"]
    ordered = order_payloads("xss", xss, True)
    assert ordered[-1] == "&#60;script&#62;alert(1)"  # encoded variant last
    assert ordered == order_payloads("xss", xss, True), "ordering must be deterministic"

    # Disabled keeps the original order; unknown check untouched.
    assert order_payloads("rce", rce, False) == rce
    assert order_payloads("rce", rce, "off") == rce
    assert order_payloads("custom_check", rce, True) == rce
    assert family_rank("sqli", "' OR 1=1#")[1] == "sqli_tautology"
    assert normalize_payload_order(True) == "prior" and normalize_payload_order("off") == "off"
    assert normalize_payload_order("bogus") == "off"


class _AnalyzeStub(BaseCheck):
    name = "sqli"
    description = "analyze-branch stub"
    severity = "high"
    passive = False

    def __init__(self, payloads: list[str], hit_on: str | None = None) -> None:
        self._payloads = payloads
        self._hit_on = hit_on
        self.seen: list[str] = []

    def get_payloads(self) -> list[str]:
        return list(self._payloads)

    async def analyze(self, original_req, mutated_req, point, payload, response):
        self.seen.append(payload)
        if self._hit_on is not None and payload == self._hit_on:
            return Finding(type="sqli", name="SQLi", url=mutated_req.url, severity="high", parameter=point.name)
        return None


@pytest.mark.asyncio
async def test_engine_payload_order_analyze_branch() -> None:
    shuffled = ["admin'--", "'", "' OR 1=1#"]
    check = _AnalyzeStub(shuffled)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), payload_order="prior")
    engine.register_check(check)
    await engine.run_active_on_requests([_req()], check_names=["sqli"])
    assert check.seen == ["' OR 1=1#", "'", "admin'--"]

    off_check = _AnalyzeStub(shuffled)
    engine2 = ScanEngine(db_path=":memory:", http_client=_FakeClient(), payload_order=False)
    engine2.register_check(off_check)
    await engine2.run_active_on_requests([_req()], check_names=["sqli"])
    assert off_check.seen == shuffled


class _PipeRceStub(BaseActiveCheck):
    name = "rce"
    description = "pipeline BaseActiveCheck stub"
    severity = "critical"
    passive = False

    def get_payloads(self) -> list[str]:
        return ["`sleep 5`", ";id"]

    async def analyze(self, original_req, mutated_req, point, payload, response):
        return None


@pytest.mark.asyncio
async def test_engine_payload_order_base_active_check_and_flag() -> None:
    client = _FakeClient()
    check = _PipeRceStub()
    engine = ScanEngine(db_path=":memory:", http_client=client, payload_order=True)
    engine.register_check(check)
    await engine.run_active_on_requests([_req("http://target/item?q=x")], check_names=["rce"])
    assert check._payload_order_enabled is True
    # First mutated payload sent for the point must be the rce_id family (`;id`);
    # the unmutated URL is the engine's fingerprint probe.
    point_urls = [u for u in client.sent_urls if "item?q=" in u and u != "http://target/item?q=x"]
    assert point_urls, client.sent_urls
    assert ";id" in point_urls[0] or "%3Bid" in point_urls[0], point_urls[:3]


# ── B1/B2: stats + early-stop ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_scan_stats_analyze_branch_and_file(tmp_path) -> None:
    stats_path = tmp_path / "stats.json"
    check = _AnalyzeStub(["a", "b", "' OR 1=1#", "c"], hit_on="' OR 1=1#")
    engine = ScanEngine(
        db_path=":memory:",
        http_client=_FakeClient(),
        scan_stats_path=str(stats_path),
        early_stop_cap=0,
        payload_order="off",
        ml_triage_mode="off",
        dedup_tasks=False,
    )
    engine.register_check(check)
    findings = await engine.run_active_on_requests([_req()], check_names=["sqli"])
    assert len(findings) == 1

    assert stats_path.is_file()
    data = json.loads(stats_path.read_text(encoding="utf-8"))
    assert data["schema"] == "pentool.scan_stats.v1"
    assert data["config"] == {
        "early_stop_cap": 0,
        "payload_order": "off",
        "ml_triage_mode": "off",
        "dedup_tasks": False,
    }
    assert data["summary"]["duplicate_groups"] == 0
    assert data["summary"]["dedup_saved"] == 0
    assert data["summary"]["dedup_potential_saved"] == 0
    assert data["summary"]["dedup_applied"] is False
    assert data["summary"]["tasks_total"] == 1
    assert data["summary"]["tasks_with_findings"] == 1
    task = data["tasks"][0]
    assert task["check"] == "sqli"
    assert task["attempts_sent"] == 3
    assert task["hit_index"] == 3
    assert task["stop_reason"] == "done"
    assert task["finding_count"] == 1
    assert task["finding_types"] == ["sqli"] and task["primary_type"] == "sqli"
    assert isinstance(task["elapsed_ms"], int)
    assert engine.get_scan_stats() == data


class _PipeStub(BaseCheck):
    name = "stub_pipe"
    description = "pipeline stub"
    severity = "medium"
    passive = False
    uses_scan_pipeline = True
    uses_analyze_api = False

    def __init__(self, calls: int = 2, finding_at: int | None = None, findings: list | None = None) -> None:
        self.calls = calls
        self.finding_at = finding_at
        self.findings = findings
        self.sent = 0

    async def scan(self, request, response, http_client, **kwargs):
        for i in range(self.calls):
            self.sent += 1
            await http_client.get(request.url)
            if self.finding_at is not None and i + 1 == self.finding_at:
                return [Finding(type="xss", name="Reflected XSS", url=request.url, severity="medium", parameter="q")]
        return list(self.findings or [])


@pytest.mark.asyncio
async def test_scan_stats_pipeline_branch_and_api_passthrough(tmp_path) -> None:
    stats_path = tmp_path / "pipe.json"
    check = _PipeStub(calls=2, finding_at=2)
    client = _FakeClient()
    engine = ScanEngine(db_path=":memory:", http_client=client, scan_stats_path=str(stats_path))
    engine.register_check(check)
    await engine.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["check"] == "stub_pipe"
    assert task["attempts_sent"] == 2
    assert task["hit_index"] == 2  # pipeline approximation: attempts at accepted finding
    assert task["finding_count"] == 1 and task["finding_types"] == ["xss"]
    assert task["stop_reason"] == "done"

    from pentool.api.scanner_api import ScannerAPI

    api = ScannerAPI(db_path=":memory:")
    api.configure_engine(
        early_stop_cap=7, payload_order=True, ml_triage_mode="advisory", scan_stats_path=str(stats_path)
    )
    eng = api._get_engine()
    assert (eng._early_stop_cap, eng._payload_order, eng._ml_triage_mode, eng._scan_stats_path) == (
        7,
        "prior",
        "advisory",
        str(stats_path),
    )
    assert api.get_scan_stats() == {}
    api.configure_engine(payload_order=False, ml_triage_mode="bogus")
    assert (eng._payload_order, eng._ml_triage_mode) == ("off", "off")


@pytest.mark.asyncio
async def test_early_stop_pipeline_cap_and_off_default() -> None:
    capped = _PipeStub(calls=10)
    client = _FakeClient()
    engine = ScanEngine(db_path=":memory:", http_client=client, early_stop_cap=3)
    engine.register_check(capped)
    await engine.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 3
    assert task["stop_reason"] == "early_stop"
    assert capped.sent >= 4, "stub loop keeps iterating after the gate (inert responses)"
    assert client.get_calls <= 4, "only cap attempts + 1 fingerprint hit the real client"

    uncapped = _PipeStub(calls=10)
    engine2 = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=0)
    engine2.register_check(uncapped)
    await engine2.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    task2 = engine2.get_scan_stats()["tasks"][0]
    assert task2["attempts_sent"] == 10
    assert task2["stop_reason"] == "done"


@pytest.mark.asyncio
async def test_early_stop_finding_before_cap_keeps_done() -> None:
    check = _PipeStub(calls=5, finding_at=2)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=3)
    engine.register_check(check)
    findings = await engine.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    assert len(findings) == 1
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 2
    assert task["stop_reason"] == "done"
    assert task["finding_count"] == 1


@pytest.mark.asyncio
async def test_early_stop_analyze_branch() -> None:
    check = _AnalyzeStub([f"p{i}" for i in range(10)])
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=4)
    engine.register_check(check)
    await engine.run_active_on_requests([_req()], check_names=["sqli"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 4
    assert task["stop_reason"] == "early_stop"
    assert check.seen == ["p0", "p1", "p2", "p3"]


# ── B4: FindingTriage proof-filter ────────────────────────────────────────────


def _noise_samples() -> list[tuple[str, Finding]]:
    return [
        (
            "ssrf_indicator_echo",
            _finding(
                "ssrf",
                "SSRF (POST)",
                "SSRF indicator: AWS IAM credentials path (confidence: 2 signature(s))",
                parameter="txtName",
            ),
        ),
        (
            "broken_auth_auth_page",
            _finding(
                "broken_auth",
                "Broken Authentication — No Credentials Required",
                "Endpoint accessible without auth headers (orig=200→unauth=200, body_len=5427)",
            ),
        ),
        (
            "xss_php_error_echo",
            _finding(
                "xss",
                "Reflected XSS (GET)",
                "[get:page] found: …Warning: include(): Failed opening ''-alert('x')-'' for inclusion…",
            ),
        ),
        (
            "host_header_info",
            _finding(
                "host_header_injection",
                "Host Header Injection via X-Forwarded-Host",
                "X-Forwarded-Host: evil.pentool.test reflected in response body",
                response_raw="HTTP/1.1 200 OK\r\nServer: Apache\r\n\r\nphpinfo()",
            ),
        ),
    ]


def _positive_samples() -> list[Finding]:
    return [
        _finding("sqli", "SQL Injection Error-based (GET)", "[get:id] DB(mysql) error: 'SQL syntax'"),
        _finding(
            "sqli", "SQL Injection Login Bypass (JSON)", "login succeeded with injection payload (token/JWT issued)"
        ),
        _finding("xss", "Reflected XSS (GET)", "[get:name] found: …<pre>Hello '-alert(x)-'</pre>…"),
        _finding(
            "rce", "RCE / Command Injection (POST)", "[post:ip] id command output: uid=33(www-data) gid=33(www-data)"
        ),
        _finding("rce", "RCE Time-based Blind (GET)", "[get:page] Response delayed 13.09s (baseline 0.02s)"),
        _finding("lfi", "LFI / Path Traversal (GET)", "[get:page] File signature: Linux /etc/passwd"),
        _finding(
            "path_traversal",
            "Path Traversal (GET)",
            "GET [get:page] Path Traversal — file signature: Linux /etc/passwd",
        ),
        _finding(
            "ssrf",
            "SSRF Local Fetch (GET)",
            "[get:url] local-fetch differential (internal marker): internal URL returned HTML",
        ),
        _finding("ssrf", "SSRF Internal Fetch (GET)", "[get:url] seed internal URL fetched: response HTML"),
        _finding("ssrf", "SSRF (GET)", "SSRF indicator: AWS IAM credentials path", oob_confirmed=True),
        _finding(
            "broken_auth",
            "Broken Authentication — No Credentials Required",
            "Endpoint accessible without auth headers (orig=401→unauth=200, body_len=400)",
        ),
        _finding("broken_auth", "Broken Authentication — Token Bypass", "Auth bypass with 'null': status=200"),
        _finding(
            "host_header_injection",
            "Host Header Injection via X-Forwarded-Host",
            "X-Forwarded-Host: evil.pentool.test reflected in response body",
            response_raw="HTTP/1.1 302 Found\r\nLocation: https://evil.pentool.test/",
        ),
    ]


def test_triage_classifies_noise_and_keeps_positive_proofs() -> None:
    for expected_rule, finding in _noise_samples():
        assert classify_noise(finding) == expected_rule, (expected_rule, finding.name, finding.evidence)
    for finding in _positive_samples():
        assert classify_noise(finding) is None, f"TP-like finding misclassified: {finding.name} {finding.evidence[:80]}"
    assert normalize_triage_mode("ADVISORY") == "advisory"
    assert normalize_triage_mode("bogus") == "off"
    assert normalize_triage_mode(None) == "off"


def test_triage_modes_off_advisory_enforce() -> None:
    noise = _noise_samples()[3][1]
    keep, rule = apply_triage(noise, "off")
    assert (keep, rule) == (True, None)
    assert not hasattr(noise, "ml_triage")

    keep, rule = apply_triage(noise, "advisory")
    assert (keep, rule) == (True, "host_header_info")
    assert noise.ml_triage == "advisory:host_header_info"
    assert "triage-advisory:host_header_info" in noise.tags

    dropped_finding = _noise_samples()[0][1]
    keep, rule = apply_triage(dropped_finding, "enforce")
    assert (keep, rule) == (False, "ssrf_indicator_echo")

    tp = _positive_samples()[0]
    keep, rule = apply_triage(tp, "enforce")
    assert (keep, rule) == (True, None)


@pytest.mark.asyncio
async def test_engine_triage_enforce_and_advisory() -> None:
    noise = _finding(
        "host_header_injection",
        "Host Header Injection via X-Forwarded-Host",
        "X-Forwarded-Host: evil.pentool.test reflected in response body",
        response_raw="HTTP/1.1 200 OK\r\n\r\nphpinfo()",
    )
    tp = _finding("sqli", "SQL Injection Error-based (GET)", "[get:id] DB(mysql) error: 'SQL syntax'")

    check_e = _PipeStub(calls=1, findings=[noise, tp])
    seen_e: list = []
    engine_e = ScanEngine(db_path=":memory:", http_client=_FakeClient(), ml_triage_mode="enforce")
    engine_e.register_check(check_e)
    findings_e = await engine_e.run_active_on_requests(
        [_req("http://target/")], check_names=["stub_pipe"], on_finding=seen_e.append
    )
    assert [f.type for f in findings_e] == ["sqli"], findings_e
    assert [f.type for f in seen_e] == ["sqli"]
    triage_e = engine_e.get_scan_stats()["summary"]["triage"]
    assert triage_e == {"mode": "enforce", "advisory": 0, "dropped": 1, "by_rule": {"host_header_info": 1}}

    noise2 = _finding(
        "host_header_injection",
        "Host Header Injection via X-Forwarded-Host",
        "X-Forwarded-Host: evil.pentool.test reflected in response body",
        response_raw="HTTP/1.1 200 OK\r\n\r\nphpinfo()",
    )
    check_a = _PipeStub(calls=1, findings=[noise2, tp])
    engine_a = ScanEngine(db_path=":memory:", http_client=_FakeClient(), ml_triage_mode="advisory")
    engine_a.register_check(check_a)
    findings_a = await engine_a.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    assert len(findings_a) == 2
    assert getattr(noise2, "ml_triage", "") == "advisory:host_header_info"
    assert "triage-advisory:host_header_info" in noise2.tags
    triage_a = engine_a.get_scan_stats()["summary"]["triage"]
    assert triage_a == {"mode": "advisory", "advisory": 1, "dropped": 0, "by_rule": {"host_header_info": 1}}

    noise3 = _finding(
        "host_header_injection",
        "Host Header Injection via X-Forwarded-Host",
        "X-Forwarded-Host: evil.pentool.test reflected in response body",
    )
    check_o = _PipeStub(calls=1, findings=[noise3, tp])
    engine_o = ScanEngine(db_path=":memory:", http_client=_FakeClient(), ml_triage_mode="off")
    engine_o.register_check(check_o)
    findings_o = await engine_o.run_active_on_requests([_req("http://target/")], check_names=["stub_pipe"])
    assert len(findings_o) == 2
    assert not hasattr(noise3, "ml_triage")


@pytest.mark.asyncio
async def test_triage_enforce_drops_all_four_noise_classes() -> None:
    noise = [f for _rule, f in _noise_samples()]
    tp = _finding("sqli", "SQL Injection Error-based (GET)", "[get:id] DB(mysql) error: 'SQL syntax'")
    check = _PipeStub(calls=1, findings=[*noise, tp])
    seen: list = []
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), ml_triage_mode="enforce")
    engine.register_check(check)
    findings = await engine.run_active_on_requests(
        [_req("http://target/")], check_names=["stub_pipe"], on_finding=seen.append
    )
    assert [f.type for f in findings] == ["sqli"]
    assert [f.type for f in seen] == ["sqli"]
    triage = engine.get_scan_stats()["summary"]["triage"]
    assert triage["mode"] == "enforce"
    assert triage["dropped"] == 4 and triage["advisory"] == 0
    assert triage["by_rule"] == {
        "broken_auth_auth_page": 1,
        "host_header_info": 1,
        "ssrf_indicator_echo": 1,
        "xss_php_error_echo": 1,
    }


# ── Phase 1 follow-up: login-bypass early-stop exemption (after7) ─────────────


class _LoginPipeStub(BaseCheck):
    """sqli-like pipeline check declaring the login-bypass attempt floor."""

    name = "sqli"
    description = "login-bypass pipeline stub"
    severity = "high"
    passive = False
    uses_scan_pipeline = True
    uses_analyze_api = False
    login_bypass_min_attempts = 70

    def __init__(self, calls: int = 80, hit_at: int | None = None) -> None:
        self.calls = calls
        self.hit_at = hit_at
        self.sent = 0

    async def scan(self, request, response, http_client, **kwargs):
        for i in range(self.calls):
            self.sent += 1
            await http_client.get(request.url)
            if self.hit_at is not None and i + 1 == self.hit_at:
                return [
                    Finding(
                        type="sqli",
                        name="SQL Injection Login Bypass (JSON)",
                        url=request.url,
                        severity="high",
                        parameter="email",
                    )
                ]
        return []


class _AnalyzeLoginStub(_AnalyzeStub):
    login_bypass_min_attempts = 70


def test_real_sqli_check_declares_login_bypass_floor() -> None:
    from pentool.modules.scanner.checks.sqli import SQLiCheck

    assert SQLiCheck.login_bypass_min_attempts == 70


@pytest.mark.asyncio
async def test_early_stop_k12_still_caps_normal_sqli_sweep() -> None:
    stub = _LoginPipeStub(calls=30)
    client = _FakeClient()
    engine = ScanEngine(db_path=":memory:", http_client=client, early_stop_cap=12)
    engine.register_check(stub)
    await engine.run_active_on_requests([_req("http://dvwa/vulnerabilities/sqli/?id=1")], check_names=["sqli"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 12
    assert task["stop_reason"] == "early_stop"
    assert stub.sent >= 13, "payload loop continues with inert responses after the cap"
    assert client.get_calls <= 13, "only 12 attempts + 1 fingerprint reach the real client"


@pytest.mark.asyncio
async def test_early_stop_k12_login_bypass_task_reaches_attempt_66() -> None:
    # Credential field (email) on a login path.
    stub = _LoginPipeStub(calls=80, hit_at=66)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=12)
    engine.register_check(stub)
    findings = await engine.run_active_on_requests(
        [_req("http://juice/rest/user/login?email=test")], check_names=["sqli"]
    )
    assert len(findings) == 1
    assert findings[0].name == "SQL Injection Login Bypass (JSON)"
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 66
    assert task["hit_index"] == 66
    assert task["stop_reason"] == "done"
    assert task["finding_count"] == 1 and task["finding_types"] == ["sqli"]

    # Login-like path alone (non-credential query param name) also exempts.
    stub_path = _LoginPipeStub(calls=80, hit_at=66)
    engine_path = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=12)
    engine_path.register_check(stub_path)
    findings_path = await engine_path.run_active_on_requests([_req("http://app/auth/step?x=1")], check_names=["sqli"])
    assert len(findings_path) == 1
    task_path = engine_path.get_scan_stats()["tasks"][0]
    assert task_path["attempts_sent"] == 66 and task_path["stop_reason"] == "done"


@pytest.mark.asyncio
async def test_early_stop_login_bypass_floor_still_caps_at_70() -> None:
    stub = _LoginPipeStub(calls=100, hit_at=None)
    client = _FakeClient()
    engine = ScanEngine(db_path=":memory:", http_client=client, early_stop_cap=12)
    engine.register_check(stub)
    await engine.run_active_on_requests([_req("http://juice/rest/user/login?email=test")], check_names=["sqli"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 70
    assert task["stop_reason"] == "early_stop"
    assert client.get_calls <= 71


@pytest.mark.asyncio
async def test_early_stop_explicit_off_unchanged_for_login_tasks() -> None:
    stub = _LoginPipeStub(calls=20, hit_at=None)
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=0)
    engine.register_check(stub)
    await engine.run_active_on_requests([_req("http://juice/rest/user/login?email=test")], check_names=["sqli"])
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 20
    assert task["stop_reason"] == "done"


def test_engine_release_defaults() -> None:
    engine = ScanEngine(db_path=":memory:")
    assert engine._early_stop_cap == 12
    assert engine._payload_order == "prior"
    assert engine._ml_triage_mode == "enforce"
    assert engine._dedup_tasks is True
    assert engine._scan_stats_path == ""

    from pentool.api.scanner_api import ScannerAPI

    api = ScannerAPI(db_path=":memory:")
    e = api._get_engine()
    assert (e._early_stop_cap, e._payload_order, e._ml_triage_mode, e._dedup_tasks) == (
        12,
        "prior",
        "enforce",
        True,
    )
    api.configure_engine(early_stop_cap=0, payload_order=False, ml_triage_mode="off", dedup_tasks=False)
    assert (e._early_stop_cap, e._payload_order, e._ml_triage_mode, e._dedup_tasks) == (0, "off", "off", False)


@pytest.mark.asyncio
async def test_early_stop_login_exemption_analyze_branch() -> None:
    payloads = [f"p{i}" for i in range(80)]
    check = _AnalyzeLoginStub(payloads, hit_on="p65")
    engine = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=12)
    engine.register_check(check)
    findings = await engine.run_active_on_requests(
        [_req("http://juice/rest/user/login?email=test")], check_names=["sqli"]
    )
    assert len(findings) == 1
    task = engine.get_scan_stats()["tasks"][0]
    assert task["attempts_sent"] == 66 and task["hit_index"] == 66 and task["stop_reason"] == "done"

    normal = _AnalyzeLoginStub(payloads, hit_on=None)
    engine_n = ScanEngine(db_path=":memory:", http_client=_FakeClient(), early_stop_cap=12)
    engine_n.register_check(normal)
    await engine_n.run_active_on_requests([_req("http://dvwa/vulnerabilities/sqli/?id=1")], check_names=["sqli"])
    task_n = engine_n.get_scan_stats()["tasks"][0]
    assert task_n["attempts_sent"] == 12 and task_n["stop_reason"] == "early_stop"
