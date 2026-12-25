"""PRO scanner low-recall fixes (2026-12-24 audits):

- path-segment injection points for generic string segments + URL-decoded
  originals + encoded mutation that preserves the query string;
- session/CSRF cookies and button/nav params skipped by default (opt-in flags);
- SQLi: infrastructure/auth DB errors are not SQLi, baseline must differ,
  SQLiUnionCheck request_raw is a real HTTP request, time-based blind requires
  a repeated delay with a fresh baseline sample;
- XSS: no finding on 5xx/error/JSON/title-only pages, payload list capped;
- LFI/path_traversal: unified deduplicated payload family capped at 150 and
  baseline diff-skip enabled;
- SSRF: generic internal local-fetch differential finding, no finding for an
  unchanged baseline;
- engine: request budget (total/per-target/per-check), honest estimator,
  failed/timed-out tasks are not marked completed.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck
from pentool.modules.scanner.checks.lfi import LFICheck
from pentool.modules.scanner.checks.lfi import _build_all_payloads as lfi_payloads
from pentool.modules.scanner.checks.path_traversal import PathTraversalCheck
from pentool.modules.scanner.checks.path_traversal import _build_all_payloads as pt_payloads
from pentool.modules.scanner.checks.sqli import SQLiCheck, SQLiUnionCheck, _has_db_error
from pentool.modules.scanner.checks.ssrf import SSRFCheck, _check_ssrf
from pentool.modules.scanner.checks.xss import XSSCheck, _build_payload_list, _make_marker
from pentool.modules.scanner.engine import ScanEngine, _RequestBudget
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


# ── Mutator: path points, cookie/button skips ──────────────────────────────────


def test_vampi_generic_path_segment_is_a_point_and_mutates_encoded() -> None:
    mutator = RequestMutator()
    req = _req("http://127.0.0.1:8088/users/v1/name1%27")
    points = mutator.extract_points(req)
    path_points = [p for p in points if p.kind == "path"]
    assert [p.name for p in path_points] == ["path[2]"], path_points
    assert path_points[0].original_value == "name1'", "original value must be URL-decoded"
    mutated = mutator.mutate(req, path_points[0], "' OR 1=1--")
    assert "/users/v1/" in mutated.url
    assert "%27%20OR%201%3D1--" in mutated.url, mutated.url
    assert "127.0.0.1:8088" in mutated.url


def test_juice_extensionless_path_point_query_preserved_and_static_file_skipped() -> None:
    mutator = RequestMutator()
    # Static file extensions (.md/.bak/.pyc/.gg/...) are not path points (Phase 2
    # static-ext gate); extensionless API segments keep their point.
    ftp_req = _req("http://shop/ftp/package.json.bak%2500.md")
    assert [p for p in mutator.extract_points(ftp_req) if p.kind == "path"] == []

    api_req = _req("http://shop/api/Users")
    api_points = [p for p in mutator.extract_points(api_req) if p.kind == "path"]
    assert api_points and api_points[0].name == "path[1]", api_points
    assert api_points[0].original_value == "Users"
    mutated_api = mutator.mutate(api_req, api_points[0], "../../../../etc/passwd")
    assert "/api/../../../../etc/passwd" in mutated_api.url, mutated_api.url

    # numeric segment keeps working and the query string survives mutation
    num_req = _req("https://example.test/api/123?q=hello")
    num_point = next(p for p in mutator.extract_points(num_req) if p.kind == "path")
    assert num_point.name == "path:123"
    mutated = mutator.mutate(num_req, num_point, "999")
    assert mutated.url.endswith("/api/999?q=hello"), mutated.url


def test_version_and_static_segments_are_skipped_and_no_generic_with_params() -> None:
    mutator = RequestMutator()
    assert [p for p in mutator.extract_points(_req("http://api/users/v1")) if p.kind == "path"] == []
    assert [p for p in mutator.extract_points(_req("http://app/static")) if p.kind == "path"] == []
    # request already has a query param: no generic path point is added on top
    req = _req("https://example.test/rest/products/search?q=apple")
    points = mutator.extract_points(req)
    assert [p.kind for p in points if p.kind == "path"] == []
    assert any(p.kind == "get" and p.name == "q" for p in points)


def test_session_cookies_and_button_params_skipped_by_default() -> None:
    req = _req(
        "https://example.test/vulnerabilities/sqli/?id=1&Submit=Submit&form=submit&action=Login",
        headers={"Cookie": "PHPSESSID=abcdef; security=low; sid=abc"},
    )
    default_points = RequestMutator().extract_points(req)
    names = [(p.kind, p.name) for p in default_points]
    assert ("get", "id") in names
    assert not any(k == "get" and n in {"Submit", "form", "action"} for k, n in names), names
    assert not any(k == "cookie" and n in {"PHPSESSID", "security"} for k, n in names), names
    assert ("cookie", "sid") in names

    opted_in = RequestMutator(inject_cookies=True, inject_buttons=True).extract_points(req)
    opt_names = [(p.kind, p.name) for p in opted_in]
    assert ("cookie", "PHPSESSID") in opt_names and ("cookie", "security") in opt_names
    assert ("get", "Submit") in opt_names and ("get", "form") in opt_names


# ── SQLi: infra errors, union request_raw, time-based confirmation ─────────────


DVWA_INFRA = (
    "Fatal error: Uncaught PDOException: SQLSTATE[HY000] [2002] Cannot assign requested address "
    "in /var/www/html/dvwa/includes/dvwaPage.inc.php:1 Stack trace: #0 {main} thrown in login.php(8)"
)
REAL_SQL_ERROR = "You have an error in your SQL syntax; check the manual that corresponds to your MySQL server"


def test_infra_db_errors_are_not_sqli() -> None:
    assert _has_db_error(DVWA_INFRA)[0] is False
    assert _has_db_error("SQLSTATE[HY000] [2003] Can't connect to MySQL server")[0] is False
    assert _has_db_error("PDOException: SQLSTATE[42000]: Syntax error")[0] is False
    assert _has_db_error("Access denied for user 'root'@'localhost'")[0] is False
    assert _has_db_error(REAL_SQL_ERROR)[0] is True


@pytest.mark.asyncio
async def test_sqli_analyze_rejects_infra_error_and_baseline_error_pages() -> None:
    check = SQLiCheck()
    req = _req("http://target/item?id=1")
    point = InjectionPoint(kind="get", name="id", original_value="1")
    infra_resp = ParsedResponse(500, "Error", {}, DVWA_INFRA)
    assert await check.analyze(req, req, point, "'", infra_resp) is None

    # every response (including baseline) carries the infra error -> no finding
    class InfraClient:
        async def send(self, request):
            return ParsedResponse(500, "Error", {}, DVWA_INFRA)

    findings = await check.scan(req, None, InfraClient())
    assert findings == []


@pytest.mark.asyncio
async def test_sqli_union_request_raw_is_a_real_http_request() -> None:
    check = SQLiUnionCheck()
    req = _req("http://target/api?id=1")
    mutated = _req("http://target/api?id=1' UNION SELECT 1,2,3--")
    point = InjectionPoint(kind="get", name="id", original_value="1")
    resp = ParsedResponse(500, "Error", {}, REAL_SQL_ERROR)
    finding = await check.analyze(req, mutated, point, "' UNION SELECT 1,2,3--", resp)
    assert finding is not None
    assert finding.request_raw.startswith("GET "), finding.request_raw[:60]
    assert "UNION" in finding.request_raw
    assert not finding.request_raw.startswith("HTTP/1.1")


@pytest.mark.asyncio
async def test_time_blind_requires_repeat_and_fresh_baseline(monkeypatch) -> None:
    import pentool.modules.scanner.checks.base_phased as base_phased

    def make(_check):
        class Client:
            async def send(self, request):
                return ParsedResponse(200, "OK", {}, "ok")

        mutator = RequestMutator()
        req = _req("http://target/item?id=1")
        point = InjectionPoint(kind="get", name="id", original_value="1")
        return mutator, req, point, Client()

    async def run(monkeypatch, stamps):
        it = iter(stamps)
        monkeypatch.setattr(base_phased, "time", MagicMock(monotonic=lambda: next(it)))
        mutator, req, point, client = make(SQLiCheck)
        check = SQLiCheck()
        return await check._time_blind_hit(
            req,
            point,
            mutator,
            client,
            threshold_extra=3.0,
            threshold_min=4.5,
            payload_batches=[("generic", ["' AND SLEEP(5)--"])],
            waf_variants=lambda p: [],
        )

    # High-latency baseline (loaded target): sweep is skipped before any payload.
    slow = [0.0, 3.0, 0.0, 3.1, 0.0, 3.05]
    assert await run(monkeypatch, slow) is None

    # Load-induced spike: payload looks slow, but the fresh baseline samples are
    # just as slow, so the sweep aborts and the probe is NOT reported.
    # calls: baseline x3, payload (5s), control (0s), fresh baseline x2 (6s, 6s) -> abort
    load = [0.0, 0.01, 0.0, 0.02, 0.0, 0.01, 10.0, 15.0, 16.0, 16.01, 20.0, 26.0, 30.0, 36.0]
    assert await run(monkeypatch, load) is None

    # Genuine delay: payload is slow three times (initial + two repeats), the
    # same-length benign control is fast, fresh baseline samples are fast.
    real = [
        0.0,
        0.01,
        0.0,
        0.02,
        0.0,
        0.01,  # baseline x3
        10.0,
        15.1,  # payload (5.1s)
        16.0,
        16.01,  # benign control (0.01s)
        20.0,
        20.01,
        22.0,
        22.02,  # fresh baseline x2
        30.0,
        35.2,  # repeat 1 (5.2s)
        40.0,
        45.3,  # repeat 2 (5.3s)
    ]
    hit = await run(monkeypatch, real)
    assert hit is not None
    _mutated, payload, base_now, threshold, elapsed, _label, _resp = hit
    assert payload == "' AND SLEEP(5)--"
    assert elapsed >= 4.5 and base_now < 1.0 and threshold >= 4.5

    # Inconsistent repeat (13s then 2s, 3s): a single spike is not confirmed.
    flaky = [
        0.0,
        0.01,
        0.0,
        0.02,
        0.0,
        0.01,
        10.0,
        23.0,
        24.0,
        24.01,
        25.0,
        25.01,
        26.0,
        26.02,
        30.0,
        32.0,
        34.0,
        37.0,
    ]
    assert await run(monkeypatch, flaky) is None


# ── XSS: error pages, title-only reflection, JSON, payload cap ─────────────────


def _marker_payload(tag: str = "img") -> tuple[str, str]:
    return _make_marker("<img src=x onerror=alert(1)>")


@pytest.mark.asyncio
async def test_xss_rejects_error_page_title_only_json_and_5xx() -> None:
    check = XSSCheck()
    req = _req("http://shop/rest/products/search?q=x")
    point = InjectionPoint(kind="get", name="q", original_value="x")
    marker, payload = _marker_payload()

    error_page = ParsedResponse(
        500, "Error", {"content-type": "text/html"}, f"<html><body>SQLITE_ERROR: {marker}</body></html>"
    )
    assert await check.analyze(req, req, point, payload, error_page) is None

    title_only = ParsedResponse(
        200, "OK", {"content-type": "text/html"}, f"<html><head><title>{marker}</title></head><body>ok</body></html>"
    )
    assert await check.analyze(req, req, point, payload, title_only) is None

    json_body = ParsedResponse(200, "OK", {"content-type": "application/json"}, '{"echo": "' + marker + '"}')
    assert await check.analyze(req, req, point, payload, json_body) is None

    ok_page = ParsedResponse(
        200, "OK", {"content-type": "text/html"}, f"<html><body>Hello {marker} there</body></html>"
    )
    finding = await check.analyze(req, req, point, payload, ok_page)
    assert finding is not None and finding.type == "xss"


def test_xss_payload_lists_are_capped() -> None:
    for ctx in ("none", "html_body", "attr_double"):
        payloads = _build_payload_list(ctx, {})
        assert 0 < len(payloads) <= 180, f"{ctx}: {len(payloads)} payloads"
    assert len(_build_payload_list("none", {})) <= 180


# ── LFI / Path Traversal: unified capped family + diff-skip ────────────────────


def test_lfi_and_path_traversal_payloads_are_capped_deduped_and_shared() -> None:
    php_req = _req("https://example.test/index.php?file=x")
    plain_req = _req("https://example.test/?file=x")
    for builder, req in (
        (lfi_payloads, plain_req),
        (lfi_payloads, php_req),
        (pt_payloads, plain_req),
        (pt_payloads, php_req),
    ):
        payloads = builder(req)
        assert 0 < len(payloads) <= 150, f"{builder.__module__}: {len(payloads)}"
        assert len(payloads) == len(set(payloads)), "payload family must be deduplicated"
        assert "/etc/passwd" in payloads
        assert any("..%2f" in p for p in payloads)
    assert LFICheck.use_baseline_diff_skip is True
    assert PathTraversalCheck.use_baseline_diff_skip is True
    # both families come from the same shared builder: the plain-request lists
    # overlap on the whole traversal core (only the built-in custom list differs)
    lfi_plain = set(lfi_payloads(plain_req))
    pt_plain = set(pt_payloads(plain_req))
    assert len(lfi_plain & pt_plain) >= 60


@pytest.mark.asyncio
async def test_lfi_baseline_diff_skip_skips_analysis_for_identical_responses(monkeypatch) -> None:
    check = LFICheck()
    calls = {"send": 0}

    async def fake_send(request):
        calls["send"] += 1
        return ParsedResponse(200, "OK", {}, "<html>clean page</html>")

    client = MagicMock()
    client.send = fake_send
    analyze_calls = {"n": 0}
    original_analyze = LFICheck.analyze

    async def spy_analyze(self, *args, **kwargs):
        analyze_calls["n"] += 1
        return await original_analyze(self, *args, **kwargs)

    monkeypatch.setattr(LFICheck, "analyze", spy_analyze)
    req = _req("https://example.test/?file=x")
    point = InjectionPoint(kind="get", name="file", original_value="x")
    findings = await check.scan(req, None, client, point=point, mutator=RequestMutator())
    assert findings == []
    assert calls["send"] > 50, "payload sweep still runs (diff-skip skips analysis, not sends)"
    assert analyze_calls["n"] <= 2, f"analysis ran for identical responses: {analyze_calls['n']}"


# ── SSRF: local-fetch differential ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ssrf_local_fetch_differential_detects_and_does_not_false_positive() -> None:
    assert _check_ssrf("<html>clean</html>")[0] is False  # generic HTML is not a signature

    baseline_html = "<html><body><form action='/ssrf.php'><input name='url'></form></body></html>"
    local_html = "<!DOCTYPE html><html><head><title>Local</title></head><body>It works!</body></html>"

    class LocalFetchClient:
        async def send(self, request):
            url = request.url or ""
            if "127.0.0.1" in url or "localhost" in url:
                return ParsedResponse(200, "OK", {"content-type": "text/html"}, local_html)
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, baseline_html)

    check = SSRFCheck()
    req = _req("http://bwapp/ssrf.php?url=http://example.com")
    point = InjectionPoint(kind="get", name="url", original_value="http://example.com")
    findings = await check.scan(req, None, LocalFetchClient(), point=point, mutator=RequestMutator())
    assert findings and findings[0].type == "ssrf"
    assert "Local Fetch" in findings[0].name
    assert "differential" in findings[0].evidence

    class UnchangedClient:
        async def send(self, request):
            return ParsedResponse(200, "OK", {"content-type": "text/html"}, baseline_html)

    clean = await check.scan(req, None, UnchangedClient(), point=point, mutator=RequestMutator())
    assert clean == [], "unchanged HTML baseline must not produce an SSRF finding"


# ── Engine: budget, honest estimate, failed tasks not completed ────────────────


class _FastClient:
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


def test_request_budget_caps() -> None:
    budget = _RequestBudget(5, 4, 2)
    assert budget.try_consume("a", "x") and budget.try_consume("a", "y")  # x=1, y=1, target a=2
    assert budget.try_consume("a", "x")  # x=2 hits the per-check cap
    assert not budget.try_consume("a", "x"), "per-check cap must stop the check"
    assert not budget.try_consume("b", "x"), "per-check cap applies across targets"
    assert budget.try_consume("a", "y")  # y=2, target a=4, total=4

    per_target = _RequestBudget(10, 2, 0)
    assert per_target.try_consume("a", "x") and per_target.try_consume("a", "y")
    assert not per_target.try_consume("a", "x"), "per-target cap must stop that target"
    assert per_target.try_consume("b", "x"), "other targets keep working after a target cap"

    total_budget = _RequestBudget(2, 0, 0)
    assert total_budget.try_consume("a", "x") and total_budget.try_consume("a", "x")
    assert not total_budget.try_consume("a", "x")
    assert total_budget.exhausted is True


@pytest.mark.asyncio
async def test_engine_budget_stops_scan_and_does_not_mark_tasks_completed() -> None:
    client = _FastClient()
    # Explicit early_stop_cap=0 so the request budget (not the AttemptGate) is
    # the cap under test and budget-truncated tasks stay resumable.
    engine = ScanEngine(db_path=":memory:", http_client=client, max_requests=20, early_stop_cap=0)
    engine.register_check(SQLiCheck())
    req = _req("http://example.com/page?id=1")
    findings = await engine.run_active_on_requests(seed_requests=[req])
    assert isinstance(findings, list)
    assert client.calls <= 20 + 5, f"budget ignored: {client.calls} requests sent"
    assert engine._completed_task_keys == set(), "budget-truncated tasks must stay resumable"


@pytest.mark.asyncio
async def test_engine_defaults_and_honest_estimate() -> None:
    engine = ScanEngine(db_path=":memory:")
    assert engine._max_requests == 200000
    assert engine._max_requests_per_target == 100000
    assert engine._max_requests_per_check == 30000

    estimates: list[int] = []
    client = _FastClient()
    engine2 = ScanEngine(db_path=":memory:", http_client=client, max_requests=1)
    engine2.register_check(SQLiCheck())
    await engine2.run_active_on_requests(
        seed_requests=[_req("http://example.com/p?id=1")], on_total_estimate=estimates.append
    )
    payloads = len(SQLiCheck().get_payloads())
    assert estimates and estimates[0] > payloads + 2, (estimates, payloads)


@pytest.mark.asyncio
async def test_failed_task_is_not_marked_completed() -> None:
    class RaisingCheck(BaseCheck):
        name = "raising_stub"
        description = "stub that raises"
        severity = "low"
        passive = False
        uses_scan_pipeline = True
        uses_analyze_api = False

        async def scan(self, request, response, http_client, **kwargs):
            raise RuntimeError("simulated timeout")

    engine = ScanEngine(db_path=":memory:", http_client=_FastClient())
    engine.register_check(RaisingCheck())
    await engine.run_active_on_requests(seed_requests=[_req("http://example.com/p?id=1")], check_names=["raising_stub"])
    assert engine._completed_task_keys == set()
