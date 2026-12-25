"""Sealed acceptance tests for SCANNER-QUALITY-1: Scanner detection quality Phase 1
(SCANNER-COMMERCIAL §6 SC-7..SC-13 and the SC-14 actual-request contract).

SPEC/audit: pentool/develop/specs/SCANNER-COMMERCIAL.md (§2 SC-D1..SC-D16, §3,
§6) and develop/audits/2026-12-23-scanner-quality-audit.md (§4, §6, §8).

PRO-gated at module level (skips on a core-only checkout). Offline: fake HTTP
clients only, no network, no real sleeps except the deterministic fake clients.
"""

from __future__ import annotations

import copy
import json
from unittest.mock import MagicMock
from urllib.parse import unquote_plus, urlparse

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.core.config import Config, override_config  # noqa: E402
from pentool.utils.parser import ParsedRequest, ParsedResponse  # noqa: E402


@pytest.fixture(autouse=True)
def _scanner_quality_env(tmp_path):
    """Deterministic config and a scanner_pro session for every test."""
    import pentool.core.license as lic_mod

    cfg = Config(
        db_path=str(tmp_path / "sealed.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19090,
        check_updates=False,
        recent_projects=[],
        oast_enabled=False,
        collaborator_url="",
    )
    saved = lic_mod._session_license
    lic_mod._session_license = lic_mod.LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    with override_config(cfg):
        try:
            yield
        finally:
            lic_mod._session_license = saved


def _req(url: str, *, method: str = "GET", headers: dict | None = None, body: str = "") -> ParsedRequest:
    return ParsedRequest(method=method, url=url, headers=headers or {}, body=body)


def _has_heuristic_marker(*texts: str) -> bool:
    joined = " ".join(texts).lower()
    markers = ("heuristic", "unverified", "unconfirmed", "verif", "tentative", "suspected", "requires")
    return any(marker in joined for marker in markers)


def _is_downgraded(severity: str, check_cls) -> bool:
    baseline = str(getattr(check_cls, "severity", "") or "").lower()
    severity = str(severity or "").lower()
    if severity in ("low", "info"):
        return True
    if baseline == "critical" and severity in ("high", "medium"):
        return True
    return baseline == "high" and severity == "medium"


# ══════════════════════════════════════════════════════════════════════════════
# SC-7 / SC-14 — JSON type-preserving mutations and actual mutated requests
# ══════════════════════════════════════════════════════════════════════════════


def test_json_mutation_preserves_payload_types() -> None:
    """JSON points insert object/array/bool/number/null payloads typed and keep plain strings."""
    from pentool.modules.scanner.mutator import RequestMutator

    mutator = RequestMutator()
    req = _req(
        "https://example.test/api",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"user": "1", "n": 1}',
    )
    points = mutator.extract_points(req)
    point = next((p for p in points if p.kind == "json" and p.name == "user"), None)
    assert point is not None, f"the JSON user point was not extracted: {[(p.kind, p.name) for p in points]!r}"

    expected_typed = {
        '{"$ne": null}': {"$ne": None},
        '{"$gt": ""}': {"$gt": ""},
        '{"__proto__": {"polluted": true}}': {"__proto__": {"polluted": True}},
        "[1, 2]": [1, 2],
        "true": True,
        "42": 42,
        "null": None,
    }
    for payload, expected in expected_typed.items():
        mutated = mutator.mutate(req, point, payload)
        try:
            parsed = json.loads(mutated.body)
        except ValueError as exc:
            raise AssertionError(
                f"mutating a JSON point with {payload!r} broke the JSON body: {mutated.body!r}"
            ) from exc
        actual = parsed.get("user")
        assert type(actual) is type(expected) and actual == expected, (
            f"payload {payload!r} must be inserted with its JSON type {type(expected).__name__}, "
            f"got {actual!r} ({type(actual).__name__}) in body {mutated.body!r}"
        )

    for plain_payload in ("hello", "<script>alert(1)</script>", '{"broken":'):
        mutated = mutator.mutate(req, point, plain_payload)
        parsed = json.loads(mutated.body)
        actual = parsed.get("user")
        assert isinstance(actual, str) and actual == plain_payload, (
            f"a plain/invalid-JSON payload {plain_payload!r} must stay a string, got {actual!r}"
        )

    nested_req = _req(
        "https://example.test/api",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"profile": {"user": "1"}}',
    )
    nested_point = next((p for p in mutator.extract_points(nested_req) if p.kind == "json" and p.name == "user"), None)
    assert nested_point is not None, "the nested JSON point was not extracted"
    nested_mutated = mutator.mutate(nested_req, nested_point, '{"$gt": ""}')
    nested_parsed = json.loads(nested_mutated.body)
    nested_value = nested_parsed.get("profile", {}).get("user")
    assert isinstance(nested_value, dict) and nested_value == {"$gt": ""}, (
        f"the nested JSON path lost the payload type: {nested_mutated.body!r}"
    )


async def test_nosql_and_prototype_checks_send_typed_json_requests() -> None:
    """NoSQL and prototype-pollution checks actually send JSON objects in the mutated body."""
    from pentool.modules.scanner.checks.nosql_injection import NoSQLInjectionCheck
    from pentool.modules.scanner.checks.prototype_pollution import PrototypePollutionCheck
    from pentool.modules.scanner.mutator import RequestMutator

    req = _req(
        "https://example.test/api",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"username": "alice", "password": "secret"}',  # pragma: allowlist secret
    )
    point = next((p for p in RequestMutator().extract_points(req) if p.kind == "json" and p.name == "username"), None)
    assert point is not None, "the JSON username point was not extracted"

    async def _capture_requests(check) -> list[dict]:
        bodies: list[dict] = []

        class FakeClient:
            async def send(self, request):
                try:
                    parsed = json.loads(request.body or "")
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    bodies.append(parsed)
                return ParsedResponse(200, "OK", {}, "ok")

        await check.scan(req, None, FakeClient(), point=point)
        return bodies

    nosql_bodies = await _capture_requests(NoSQLInjectionCheck())
    assert nosql_bodies, "the NoSQL check sent no JSON request"
    assert any(
        isinstance(body.get("username"), dict)
        and bool(set(body["username"]) & {"$ne", "$gt", "$regex", "$exists", "$where"})
        for body in nosql_bodies
    ), f"NoSQL operator payload was sent as a string instead of a JSON object: {nosql_bodies!r}"

    proto_bodies = await _capture_requests(PrototypePollutionCheck())
    assert proto_bodies, "the prototype-pollution check sent no JSON request"
    assert any(
        isinstance(body.get("username"), dict)
        and ("__proto__" in body["username"] or "constructor" in body["username"])
        for body in proto_bodies
    ), f"prototype-pollution payload was sent as a string instead of a JSON object: {proto_bodies!r}"


# ══════════════════════════════════════════════════════════════════════════════
# SC-8 — GraphQL SQLi phase and honest batching claims
# ══════════════════════════════════════════════════════════════════════════════


async def test_graphql_sqli_probe_is_executed() -> None:
    """GraphQLCheck sends an SQLi argument probe and reports the DB error response."""
    from pentool.modules.scanner.checks.graphql import GraphQLCheck

    req = _req(
        "http://target/graphql",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"query":"{users{id}}"}',
    )
    db_error = json.dumps(
        {"errors": [{"message": 'PostgreSQL syntax error at or near "\'" — You have an error in your SQL syntax'}]}
    )
    sent_bodies: list[str] = []

    class FakeClient:
        async def send(self, request):
            body = request.body or ""
            sent_bodies.append(body)
            if "__schema" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
            if "passwrd" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
            if "'" in body or " OR " in body.upper() or "user(" in body:
                return ParsedResponse(200, "OK", {}, db_error)
            return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

    findings = await GraphQLCheck().scan(req, None, FakeClient())
    assert any("'" in body or " OR " in body.upper() or "user(" in body for body in sent_bodies), (
        f"the GraphQL SQLi probe was not sent; bodies: {sent_bodies!r}"
    )
    sqli_findings = [
        finding
        for finding in findings
        if finding.type == "graphql"
        and ("sql" in (finding.name + " " + finding.evidence).lower() or "injection" in finding.name.lower())
    ]
    assert sqli_findings, (
        f"the SQLi DB error response was not reported as a GraphQL finding: "
        f"{[(f.name, f.evidence[:100]) for f in findings]!r}"
    )


async def test_graphql_batching_claim_is_honest() -> None:
    """Batching may be advertised in the description/doc only if the scan actually sends it."""
    import pentool.modules.scanner.checks.graphql as gql_mod
    from pentool.modules.scanner.checks.graphql import GraphQLCheck

    claim_text = " ".join(
        [
            GraphQLCheck.description or "",
            GraphQLCheck.__doc__ or "",
            gql_mod.__doc__ or "",
        ]
    ).lower()
    claims_batching = "batch" in claim_text

    req = _req(
        "http://target/graphql",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"query":"{users{id}}"}',
    )
    sent_bodies: list[str] = []

    class FakeClient:
        async def send(self, request):
            body = request.body or ""
            sent_bodies.append(body)
            return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

    findings = await GraphQLCheck().scan(req, None, FakeClient())
    assert isinstance(findings, list)

    def _looks_batched(body: str) -> bool:
        try:
            parsed = json.loads(body)
        except ValueError:
            return False
        if isinstance(parsed, list) and len(parsed) >= 2:
            return True
        if isinstance(parsed, dict):
            query = parsed.get("query")
            if isinstance(query, str) and (query.strip().startswith("[") or query.lower().count("query") >= 2):
                return True
        return False

    batch_sent = any(_looks_batched(body) for body in sent_bodies)
    assert (not claims_batching) or batch_sent, (
        f"GraphQL description/docstring claims batching but the scan never sent a batched request: {sent_bodies!r}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# SC-9 — dedup key discriminators and the verification skeleton
# ══════════════════════════════════════════════════════════════════════════════


async def test_dedup_key_distinguishes_host_and_method() -> None:
    """Two distinct findings on the same path/parameter but different hosts/methods both survive."""
    from pentool.modules.scanner.checks.sqli import SQLiCheck
    from pentool.modules.scanner.engine import ScanEngine

    mysql_error = (
        "You have an error in your SQL syntax; check the manual that corresponds "
        "to your MySQL server version for the right syntax to use near 'x'"
    )
    originals = {"http://a.test/item?id=1", "http://b.test/item?id=1"}

    class FakeClient:
        async def send(self, request):
            if request.url in originals:
                return ParsedResponse(200, "OK", {}, "<html>ok</html>")
            return ParsedResponse(500, "Error", {}, mysql_error)

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    seeds = [
        _req("http://a.test/item?id=1"),
        _req("http://b.test/item?id=1"),
        _req("http://a.test/item?id=1", method="POST"),
    ]
    engine = ScanEngine(db_path=":memory:", http_client=FakeClient())
    engine.register_check(SQLiCheck())
    try:
        findings = await engine.run_active_on_requests(seed_requests=seeds, check_names=["sqli"])
    finally:
        await engine.close()

    sqli = [f for f in findings if f.type == "sqli"]
    assert sqli, "the deterministic SQLi probe produced no findings"
    hosts = {urlparse(f.url).hostname for f in sqli}
    assert hosts == {"a.test", "b.test"}, (
        f"findings on different hosts with the same path/parameter collapsed: {[(f.url, f.parameter) for f in sqli]!r}"
    )
    a_findings = [f for f in sqli if urlparse(f.url).hostname == "a.test"]
    assert len(a_findings) == 2, (
        f"the GET and POST findings on a.test collapsed into {len(a_findings)}: "
        f"{[(f.url, f.request_raw[:20]) for f in a_findings]!r}"
    )
    request_methods = {(f.request_raw or "").split(" ", 1)[0] for f in a_findings if f.request_raw}
    assert request_methods == {"GET", "POST"}, (
        f"the deduped findings did not preserve the request method discriminator: {request_methods!r}"
    )


def test_base_check_exposes_verification_contract() -> None:
    """BaseCheck exposes the needs_verification flag and a confirm() verification hook."""
    from pentool.modules.scanner.base import BaseCheck

    assert hasattr(BaseCheck, "needs_verification"), "BaseCheck must expose needs_verification for the confirm pass"
    check = BaseCheck()
    assert isinstance(getattr(check, "needs_verification"), bool), "needs_verification must be a bool flag"
    assert callable(getattr(check, "confirm", None)), "BaseCheck must expose a confirm() verification hook"


# ══════════════════════════════════════════════════════════════════════════════
# SC-10 — verification checks (RCE, DOM XSS, OAuth)
# ══════════════════════════════════════════════════════════════════════════════


async def test_rce_echo_requires_stable_confirmation() -> None:
    """An echo that disappears on the confirmation repeat is dropped or marked unverified."""
    from pentool.modules.scanner.checks.rce import RCECheck

    req = _req("http://target/cmd?cmd=ls")
    id_body = "root@host:~# id\nuid=1000(user) gid=1000(group)\n"
    state = {"id_hits": 0}

    class FlakyRceClient:
        async def send(self, request):
            url = request.url or ""
            if "id" in url:
                state["id_hits"] += 1
                if state["id_hits"] == 1:
                    return ParsedResponse(200, "OK", {}, id_body)
                return ParsedResponse(200, "OK", {}, "<html>ok</html>")
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    findings = await RCECheck().scan(req, None, FlakyRceClient(), point=None)
    unconfirmed = []
    for finding in findings:
        if finding.type != "rce":
            continue
        downgraded = _is_downgraded(finding.severity, RCECheck)
        heuristic = _has_heuristic_marker(finding.name, finding.evidence, finding.description)
        if not (downgraded or heuristic):
            unconfirmed.append((finding.name, finding.severity, finding.evidence[:120]))
    assert unconfirmed == [], f"an unstable RCE echo was reported as a confirmed finding: {unconfirmed!r}"

    class StableRceClient:
        async def send(self, request):
            if "id" in (request.url or ""):
                return ParsedResponse(200, "OK", {}, id_body)
            return ParsedResponse(200, "OK", {}, "<html>ok</html>")

    stable_findings = await RCECheck().scan(req, None, StableRceClient(), point=None)
    assert any(f.type == "rce" for f in stable_findings), "a stable RCE echo is no longer detected"


async def test_dom_xss_safe_js_has_no_finding() -> None:
    """Safe JS with a source and a sink but no data flow must not be flagged; a real flow must be."""
    from pentool.modules.scanner.checks.dom_xss import DOMXSSCheck

    req = _req("http://x.test/safe_js")
    safe_body = "<script>var h = location.hash; document.getElementById('x').innerHTML = 'static';</script>"
    safe_findings = await DOMXSSCheck().scan(
        req, ParsedResponse(200, "OK", {"content-type": "text/html"}, safe_body), MagicMock()
    )
    assert safe_findings == [], (
        f"safe JS with source and sink but no data flow was flagged as DOM XSS: "
        f"{[(f.name, f.evidence[:120]) for f in safe_findings]!r}"
    )

    flow_body = "<script>var q = location.hash; document.getElementById('x').innerHTML = q;</script>"
    flow_findings = await DOMXSSCheck().scan(
        req, ParsedResponse(200, "OK", {"content-type": "text/html"}, flow_body), MagicMock()
    )
    assert any(f.type == "dom_xss" for f in flow_findings), "a real source-to-sink DOM XSS flow is no longer detected"


def test_oauth_only_real_oauth_parameters() -> None:
    """OAuth detection triggers only on real OAuth flow parameters, not path substrings."""
    from pentool.modules.scanner.checks.oauth import _is_oauth

    assert _is_oauth(_req("http://target/oauth/docs")) is False, (
        "the OAuth check triggered on the path substring /oauth/ without OAuth flow parameters"
    )
    assert _is_oauth(_req("http://target/blog?q=oauth")) is False
    assert _is_oauth(_req("http://target/authorize?client_id=id&response_type=code")) is True
    assert _is_oauth(_req("http://target/authorize?client_id=id&redirect_uri=https://cb")) is True


async def test_oauth_unstable_redirect_is_dropped_or_downgraded() -> None:
    """An OAuth redirect that disappears on confirmation is dropped or marked unverified."""
    from pentool.modules.scanner.checks.oauth import _EVIL_REDIRECT, OAuthCheck

    req = _req("http://target/authorize?client_id=id&redirect_uri=https://cb.example")
    state = {"calls": 0}

    class FlakyOAuthClient:
        async def send(self, request):
            state["calls"] += 1
            if state["calls"] == 1:
                return ParsedResponse(302, "Found", {"Location": _EVIL_REDIRECT}, "")
            return ParsedResponse(302, "Found", {"Location": "https://cb.example"}, "")

    findings = [f for f in await OAuthCheck().scan(req, None, FlakyOAuthClient()) if "Open Redirect" in f.name]
    unconfirmed = []
    for finding in findings:
        downgraded = _is_downgraded(finding.severity, OAuthCheck)
        heuristic = _has_heuristic_marker(finding.name, finding.evidence, finding.description)
        if not (downgraded or heuristic):
            unconfirmed.append((finding.name, finding.severity, finding.evidence[:120]))
    assert unconfirmed == [], f"an unstable OAuth redirect was reported as a confirmed finding: {unconfirmed!r}"

    class StableOAuthClient:
        async def send(self, request):
            return ParsedResponse(302, "Found", {"Location": _EVIL_REDIRECT}, "")

    stable_findings = await OAuthCheck().scan(req, None, StableOAuthClient())
    assert any("Open Redirect" in f.name for f in stable_findings), "a stable OAuth redirect is no longer detected"


# ══════════════════════════════════════════════════════════════════════════════
# SC-11 — multipart text-field extraction and mutation
# ══════════════════════════════════════════════════════════════════════════════


def test_multipart_fields_are_extracted_and_mutated() -> None:
    """Multipart text fields become points and mutation replaces the part value keeping the boundary."""
    from pentool.modules.scanner.mutator import RequestMutator

    boundary = "----PentoolBoundary"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="comment"\r\n\r\n'
        "hello\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="a.txt"\r\n'
        "Content-Type: text/plain\r\n\r\n"
        "filedata\r\n"
        f"--{boundary}--\r\n"
    )
    req = _req(
        "https://example.test/upload",
        method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        body=body,
    )
    mutator = RequestMutator()
    points = mutator.extract_points(req)
    multipart_points = [p for p in points if p.kind == "multipart"]
    assert multipart_points, f"multipart text fields were not extracted; points: {[(p.kind, p.name) for p in points]!r}"
    comment_point = next((p for p in multipart_points if p.name == "comment"), None)
    assert comment_point is not None, (
        f"the multipart text field 'comment' was not extracted: {[(p.kind, p.name) for p in multipart_points]!r}"
    )

    mutated = mutator.mutate(req, comment_point, "INJECTED")
    assert mutated.body.startswith(f"--{boundary}\r\n"), f"the multipart boundary was lost: {mutated.body[:80]!r}"
    assert mutated.body.rstrip().endswith(f"--{boundary}--"), "the closing multipart boundary was lost"
    parts = mutated.body.split(f"--{boundary}")
    comment_part = next((part for part in parts if 'name="comment"' in part), "")
    file_part = next((part for part in parts if 'name="file"' in part), "")
    assert "INJECTED" in comment_part, f"the text field value was not mutated: {comment_part!r}"
    assert "hello" not in comment_part, f"the original text field value was not replaced: {comment_part!r}"
    assert "filedata" in file_part, f"the file part content was modified: {file_part!r}"


# ══════════════════════════════════════════════════════════════════════════════
# SC-12 — header points, broken auth baseline, legacy helper
# ══════════════════════════════════════════════════════════════════════════════


def test_header_points_only_present_headers() -> None:
    """By default only the injectable headers actually present in the request become header points."""
    from pentool.modules.scanner.mutator import RequestMutator

    mutator = RequestMutator()
    req_absent = _req("https://example.test/page", headers={"Host": "example.test"})
    absent_points = [p for p in mutator.extract_points(req_absent) if p.kind == "header"]
    assert absent_points == [], (
        f"synthetic header points were created for absent headers: {[p.name for p in absent_points]!r}"
    )

    req_present = _req(
        "https://example.test/page",
        headers={"Host": "example.test", "User-Agent": "ua/1", "Referer": "https://ref.example/"},
    )
    present_points = [p for p in mutator.extract_points(req_present) if p.kind == "header"]
    assert {p.name for p in present_points} == {"User-Agent", "Referer"}, (
        f"header points must be exactly the present injectable headers: {[p.name for p in present_points]!r}"
    )
    ua_point = next(p for p in present_points if p.name == "User-Agent")
    mutated = mutator.mutate(req_present, ua_point, "INJ")
    assert mutated.headers.get("User-Agent") == "INJ", "header mutation did not update the request header"
    assert mutated.headers.get("Host") == "example.test", "header mutation changed an unrelated header"


async def test_broken_auth_compares_with_original_response() -> None:
    """Broken-auth strip must not flag a stripped response identical to the original baseline."""
    from pentool.modules.scanner.checks.broken_auth import BrokenAuthCheck

    req = _req(
        "http://target/admin",
        headers={"Authorization": "Bearer real-token"},
    )
    identical_body = "public page body content " * 5
    original_public = ParsedResponse(200, "OK", {}, identical_body)

    class IdenticalClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, identical_body)

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, identical_body)

    findings = await BrokenAuthCheck().scan(req, original_public, IdenticalClient())
    flagged = [f.name for f in findings if "No Credentials Required" in f.name]
    assert flagged == [], f"a stripped response identical to the original was reported as broken auth: {flagged!r}"

    original_protected = ParsedResponse(401, "Unauthorized", {}, "login required " * 5)

    class DifferentClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, "admin dashboard secret content " * 5)

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, "admin dashboard secret content " * 5)

    positive = await BrokenAuthCheck().scan(req, original_protected, DifferentClient())
    assert any(f.type == "broken_auth" and "No Credentials Required" in f.name for f in positive), (
        f"a real strip-auth bypass was not reported: {[f.name for f in positive]!r}"
    )


async def test_legacy_detect_injection_is_not_production_contract() -> None:
    """The legacy body-reflection helper is removed or test-only; the check ignores body reflection."""
    import pentool.modules.scanner.checks.header_injection as header_mod
    from pentool.modules.scanner.checks.header_injection import HeaderInjectionCheck

    legacy = getattr(header_mod, "_detect_injection", None)
    if legacy is not None:
        doc = (legacy.__doc__ or "").lower()
        test_only = getattr(legacy, "__test__", None) is False or "test" in doc or "legacy" in doc
        assert test_only, "the legacy _detect_injection helper is still exported as a production contract"

    class ReflectingClient:
        async def get(self, url, headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, "X-Injected: header_injected")

        async def post(self, url, body="", headers=None, **kwargs):
            return ParsedResponse(200, "OK", {}, "X-Injected: header_injected")

    findings = await HeaderInjectionCheck().scan(
        _req("https://example.test/?q=test"), None, http_client=ReflectingClient()
    )
    assert findings == [], f"body reflection alone must not produce a header-injection finding: {findings!r}"


# ══════════════════════════════════════════════════════════════════════════════
# SC-13 — noisy regexes and heuristics
# ══════════════════════════════════════════════════════════════════════════════


async def test_sensitive_data_requires_key_context() -> None:
    """A 40-char base64 token without key context must not be reported; real key context is."""
    from pentool.modules.scanner.checks.sensitive_data import SensitiveDataCheck

    token40 = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789+/ab"  # pragma: allowlist secret
    assert len(token40) == 40
    check = SensitiveDataCheck()
    req = _req("http://target/page")

    negative = await check.scan(
        req,
        ParsedResponse(200, "OK", {}, f"<html><script>var t = '{token40}';</script></html>"),
        MagicMock(),
    )
    assert negative == [], (
        f"a context-free 40-char base64 token was reported as sensitive data: {[f.name for f in negative]!r}"
    )

    positive = await check.scan(
        req,
        ParsedResponse(200, "OK", {}, f'AWS_SECRET_ACCESS_KEY = "{token40}"'),
        MagicMock(),
    )
    assert any("AWS" in f.name or "Secret" in f.name for f in positive), (
        f"a real AWS secret with key context was not reported: {[f.name for f in positive]!r}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# SC-14 — actual mutated requests (cookie / path / header / raw URL)
# ══════════════════════════════════════════════════════════════════════════════


def test_actual_mutated_requests_cookie_path_and_header() -> None:
    """Mutated requests preserve method/URL while replacing cookie, path, header and raw URL values."""
    from pentool.modules.scanner.mutator import RequestMutator

    mutator = RequestMutator()
    req = _req(
        "https://example.test/api/123?q=hello",
        headers={"Host": "example.test", "Cookie": "sid=abc; theme=dark", "User-Agent": "ua/1"},
    )
    points = mutator.extract_points(req)

    cookie_point = next(p for p in points if p.kind == "cookie" and p.name == "sid")
    mutated_cookie = mutator.mutate(req, cookie_point, "INJ")
    assert mutated_cookie.headers.get("Cookie") == "sid=INJ; theme=dark", (
        f"cookie mutation did not update only the targeted value: {mutated_cookie.headers!r}"
    )

    path_point = next(p for p in points if p.kind == "path")
    mutated_path = mutator.mutate(req, path_point, "999")
    assert mutated_path.method == "GET"
    assert "/api/999?q=hello" in mutated_path.url, f"path mutation failed: {mutated_path.url!r}"

    header_point = next((p for p in points if p.kind == "header" and p.name == "User-Agent"), None)
    assert header_point is not None, "the present User-Agent header did not produce a header point"
    mutated_header = mutator.mutate(req, header_point, "INJ")
    assert mutated_header.headers.get("User-Agent") == "INJ"

    raw_capture = "https://collab.pentool.pro/api/collab/oast/c/" + "e" * 32 + "?p=ssrf"
    get_point = next(p for p in points if p.kind == "get" and p.name == "q")
    mutated_get = mutator.mutate(req, get_point, raw_capture)
    assert f"?q={raw_capture}" in mutated_get.url, f"raw URL payload was re-encoded in the request: {mutated_get.url!r}"


# ══════════════════════════════════════════════════════════════════════════════
# Cycle-2 review regressions: GraphQL finding contract/dedup, engine confirm
# pass and RCE WAF-bypass confirmation
# ══════════════════════════════════════════════════════════════════════════════


def _graphql_seed() -> ParsedRequest:
    return _req(
        "http://target/graphql",
        method="POST",
        headers={"Content-Type": "application/json"},
        body='{"query":"{users{id}}"}',
    )


def _graphql_db_error_body() -> str:
    return json.dumps(
        {"errors": [{"message": 'PostgreSQL syntax error at or near "\'" — You have an error in your SQL syntax'}]}
    )


def _assert_graphql_finding_contract(findings: list, *, expected_names: tuple[str, ...]) -> None:
    """Every expected GraphQL finding survives and carries a real request_raw, remediation and parameter."""
    graphql = [f for f in findings if f.type == "graphql"]
    assert graphql, "the engine dropped every GraphQL finding"
    for expected in expected_names:
        assert any(expected in f.name for f in graphql), (
            f"the {expected!r} GraphQL finding is missing from the engine result: "
            f"{[(f.name, f.severity) for f in graphql]!r}"
        )
    for finding in graphql:
        assert (finding.request_raw or "").strip(), (
            f"GraphQL finding {finding.name!r} has an empty request_raw; the dedup key collapses probes"
        )
        assert (finding.remediation or "").strip(), f"GraphQL finding {finding.name!r} lost its remediation"
        assert (finding.parameter or "").strip(), (
            f"GraphQL finding {finding.name!r} has an empty parameter discriminator"
        )
        assert (finding.payload or "").strip(), f"GraphQL finding {finding.name!r} lost its payload"
        assert (finding.evidence or "").strip(), f"GraphQL finding {finding.name!r} lost its evidence"
        assert (finding.description or "").strip(), f"GraphQL finding {finding.name!r} lost its description"
        assert (finding.response_raw or "").strip(), f"GraphQL finding {finding.name!r} lost its response_raw"
    params = [f.parameter for f in graphql]
    assert len(set(params)) == len(params), (
        f"GraphQL findings share a dedup parameter: {[(f.name, f.parameter) for f in graphql]!r}"
    )


async def test_engine_keeps_graphql_introspection_and_sqli_findings() -> None:
    """Engine-level: the high GraphQL SQLi finding survives alongside introspection with a real request."""
    from pentool.modules.scanner.checks.graphql import GraphQLCheck
    from pentool.modules.scanner.engine import ScanEngine

    db_error = _graphql_db_error_body()

    class FakeClient:
        async def send(self, request):
            body = request.body or ""
            if "__schema" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"__schema":{"types":[]}}}')
            if "passwrd" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
            if "'" in body or " OR " in body.upper() or "user(" in body:
                return ParsedResponse(200, "OK", {}, db_error)
            return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, "hello")

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, "hello")

    engine = ScanEngine(db_path=":memory:", http_client=FakeClient())
    engine.register_check(GraphQLCheck())
    try:
        findings = await engine.run_active_on_requests(seed_requests=[_graphql_seed()], check_names=["graphql"])
    finally:
        await engine.close()

    _assert_graphql_finding_contract(findings, expected_names=("Introspection", "SQL Injection"))
    graphql = [f for f in findings if f.type == "graphql"]
    sql = next(f for f in graphql if "SQL Injection" in f.name)
    assert sql.severity == "high", f"the GraphQL SQLi finding must be high: {sql.severity!r}"
    assert "89" in (sql.cwe or ""), f"the GraphQL SQLi finding lost CWE-89: {sql.cwe!r}"
    assert (sql.request_raw or "").upper().startswith("POST"), (
        f"request_raw must be the actual POST probe request: {(sql.request_raw or '')[:100]!r}"
    )


async def test_engine_keeps_graphql_suggestion_and_sqli_findings() -> None:
    """Engine-level: suggestion plus SQLi error keeps both findings and the high SQLi contract."""
    from pentool.modules.scanner.checks.graphql import GraphQLCheck
    from pentool.modules.scanner.engine import ScanEngine

    db_error = _graphql_db_error_body()

    class FakeClient:
        async def send(self, request):
            body = request.body or ""
            if "__schema" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
            if "passwrd" in body:
                return ParsedResponse(200, "OK", {}, '{"errors":[{"message":"Did you mean \\"password\\"?"}]}')
            if "'" in body or " OR " in body.upper() or "user(" in body:
                return ParsedResponse(200, "OK", {}, db_error)
            return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, "hello")

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, "hello")

    engine = ScanEngine(db_path=":memory:", http_client=FakeClient())
    engine.register_check(GraphQLCheck())
    try:
        findings = await engine.run_active_on_requests(seed_requests=[_graphql_seed()], check_names=["graphql"])
    finally:
        await engine.close()

    _assert_graphql_finding_contract(findings, expected_names=("Suggestion", "SQL Injection"))
    graphql = [f for f in findings if f.type == "graphql"]
    assert not any("Introspection" in f.name for f in graphql), (
        f"introspection was reported for a clean __schema response: {[f.name for f in graphql]!r}"
    )
    sql = next(f for f in graphql if "SQL Injection" in f.name)
    assert sql.severity == "high", f"the GraphQL SQLi finding must be high: {sql.severity!r}"
    assert "89" in (sql.cwe or ""), f"the GraphQL SQLi finding lost CWE-89: {sql.cwe!r}"


async def test_engine_confirm_pass_honours_confirm_result() -> None:
    """A needs_verification check is confirmed by the engine: False drops/downgrades, True keeps the finding."""
    from pentool.modules.scanner.base import BaseCheck, Finding
    from pentool.modules.scanner.engine import ScanEngine

    class FakeClient:
        async def send(self, request):
            return ParsedResponse(200, "OK", {}, "ok")

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, "ok")

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, "ok")

    class ConfirmStubCheck(BaseCheck):
        name = "confirm_stub"
        description = "stub check with a verification hook"
        severity = "high"
        passive = False
        uses_scan_pipeline = True
        uses_analyze_api = False
        needs_verification = True

        def __init__(self, confirm_result: bool) -> None:
            self.confirm_result = confirm_result
            self.confirm_calls: list = []

        async def scan(self, request, response, http_client, **kwargs):
            return [
                Finding(
                    type="confirm_stub",
                    name="Stub finding",
                    url=request.url,
                    severity="high",
                    parameter="p",
                    evidence="stub evidence",
                    request_raw="GET / HTTP/1.1\r\n\r\n",
                )
            ]

        async def confirm(self, finding, http_client=None):
            self.confirm_calls.append(finding)
            return self.confirm_result

    req = _req("http://target/page?p=1")

    rejected_stub = ConfirmStubCheck(False)
    engine = ScanEngine(db_path=":memory:", http_client=FakeClient())
    engine.register_check(rejected_stub)
    try:
        rejected = await engine.run_active_on_requests(seed_requests=[req], check_names=["confirm_stub"])
    finally:
        await engine.close()
    assert rejected_stub.confirm_calls, "the engine never called confirm() for a needs_verification check"
    unconfirmed = []
    for finding in rejected:
        if finding.type != "confirm_stub":
            continue
        tags = list(getattr(finding, "tags", []) or [])
        downgraded = _is_downgraded(finding.severity, ConfirmStubCheck)
        heuristic = _has_heuristic_marker(finding.name, finding.evidence, finding.description, *tags)
        if not (downgraded or heuristic):
            unconfirmed.append((finding.name, finding.severity, finding.evidence[:100]))
    assert unconfirmed == [], f"a confirm()==False finding was kept as confirmed: {unconfirmed!r}"

    confirmed_stub = ConfirmStubCheck(True)
    engine2 = ScanEngine(db_path=":memory:", http_client=FakeClient())
    engine2.register_check(confirmed_stub)
    try:
        confirmed = await engine2.run_active_on_requests(seed_requests=[req], check_names=["confirm_stub"])
    finally:
        await engine2.close()
    assert confirmed_stub.confirm_calls, "the engine never called confirm() for a confirmed finding"
    kept = [f for f in confirmed if f.type == "confirm_stub"]
    assert len(kept) == 1 and kept[0].severity == "high", (
        f"a confirm()==True finding was not kept as confirmed: {[(f.type, f.severity) for f in confirmed]!r}"
    )


async def test_rce_waf_bypass_echo_requires_confirmation() -> None:
    """A transient echo on the WAF-bypass branch is dropped/downgraded; a stable bypass echo is reported."""
    from pentool.modules.scanner.checks.rce import RCECheck

    req = _req("http://target/cmd?cmd=ls")
    id_body = "root@host:~# id\nuid=1000(user) gid=1000(group)\n"

    def make_client(echo_on_every_bypass: bool):
        state = {"bypass_hits": 0}

        class WafBypassClient:
            async def send(self, request):
                url = request.url or ""
                if "id" in url and "IFS" in url:
                    state["bypass_hits"] += 1
                    if echo_on_every_bypass or state["bypass_hits"] == 1:
                        return ParsedResponse(200, "OK", {}, id_body)
                    return ParsedResponse(200, "OK", {}, "<html>ok</html>")
                return ParsedResponse(403, "Forbidden", {}, "blocked")

        return WafBypassClient(), state

    flaky, flaky_state = make_client(False)
    findings = await RCECheck().scan(req, None, flaky, point=None)
    assert flaky_state["bypass_hits"] >= 1, "the RCE WAF-bypass branch was never exercised"
    unconfirmed = []
    for finding in findings:
        if finding.type != "rce":
            continue
        tags = list(getattr(finding, "tags", []) or [])
        downgraded = _is_downgraded(finding.severity, RCECheck)
        heuristic = _has_heuristic_marker(finding.name, finding.evidence, finding.description, *tags)
        if not (downgraded or heuristic):
            unconfirmed.append((finding.name, finding.severity, finding.evidence[:120]))
    assert unconfirmed == [], f"an unstable WAF-bypass echo was reported as confirmed: {unconfirmed!r}"

    stable, stable_state = make_client(True)
    stable_findings = await RCECheck().scan(req, None, stable, point=None)
    assert stable_state["bypass_hits"] >= 1, "the RCE WAF-bypass branch was never exercised in the stable case"
    assert any(f.type == "rce" for f in stable_findings), (
        f"a stable WAF-bypass echo is no longer detected: {[(f.name, f.severity) for f in stable_findings]!r}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Cycle-3 review regressions: GraphQL finding evidence contract and SQLi
# heuristic negative control, SQLi confirm https scheme and boolean confirmation
# ══════════════════════════════════════════════════════════════════════════════


async def test_graphql_sqli_requires_db_error_context() -> None:
    """Clean 200 responses merely containing sql/mysql/sqlite text must not yield GraphQL SQL Injection."""
    from pentool.modules.scanner.checks.graphql import GraphQLCheck

    req = _graphql_seed()
    benign_bodies = [
        '{"data":{"users":[{"bio":"we support mysql and sqlite databases, not nosql"}]}}',
        '{"errors":[{"message":"mysql is not enabled on this endpoint; sqlite unavailable"}]}',
    ]

    for benign in benign_bodies:

        class CleanFake:
            async def send(self, request):
                body = request.body or ""
                if "__schema" in body or "passwrd" in body:
                    return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
                if "'" in body or " OR " in body.upper() or "user(" in body:
                    return ParsedResponse(200, "OK", {}, benign)
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

        findings = await GraphQLCheck().scan(req, None, CleanFake())
        flagged = [f for f in findings if "SQL Injection" in f.name]
        assert flagged == [], (
            f"a clean 200 response whose text only mentions databases was flagged as SQL Injection: "
            f"{[(f.name, f.severity, f.evidence[:100]) for f in flagged]!r}"
        )

    db_error = _graphql_db_error_body()

    class ErrorFake:
        async def send(self, request):
            body = request.body or ""
            if "__schema" in body or "passwrd" in body:
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
            if "'" in body or " OR " in body.upper() or "user(" in body:
                return ParsedResponse(200, "OK", {}, db_error)
            return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

    positive = await GraphQLCheck().scan(req, None, ErrorFake())
    sql_findings = [f for f in positive if "SQL Injection" in f.name]
    assert len(sql_findings) == 1, (
        f"a real DB-error response no longer yields the GraphQL SQL Injection finding: "
        f"{[(f.name, f.severity) for f in positive]!r}"
    )
    assert sql_findings[0].severity == "high", f"expected a high SQLi finding: {sql_findings[0].severity!r}"
    assert "89" in (sql_findings[0].cwe or ""), f"expected CWE-89: {sql_findings[0].cwe!r}"


async def test_sqli_confirm_preserves_https_scheme_for_error_findings() -> None:
    """SQLi error-based confirm re-sends the payload over https with a single request."""
    from pentool.modules.scanner.checks.sqli import SQLiCheck

    mysql_error = (
        "You have an error in your SQL syntax; check the manual that corresponds "
        "to your MySQL server version for the right syntax to use near 'x'"
    )

    def make_scan_client(original_url: str):
        class ScanFake:
            async def send(self, request):
                if request.url == original_url:
                    return ParsedResponse(200, "OK", {}, "<html>clean baseline</html>")
                return ParsedResponse(500, "Error", {}, mysql_error)

        return ScanFake()

    for original_url, expected_port in (
        ("https://target/item?id=1", None),
        ("https://target:8443/item?id=1", 8443),
    ):
        check = SQLiCheck()
        findings = await check.scan(_req(original_url), None, make_scan_client(original_url))
        error_findings = [f for f in findings if f.type == "sqli" and "Error-based" in f.name]
        assert error_findings, (
            f"the error-based SQLi finding was not produced for {original_url!r}: "
            f"{[(f.name, f.severity) for f in findings]!r}"
        )
        finding = error_findings[0]

        for label, http_status, body, expected in (
            ("db-error", 500, mysql_error, True),
            ("clean", 200, "<html>ok</html>", False),
        ):
            calls: list = []

            class ConfirmFake:
                async def send(self, request):
                    calls.append(request)
                    return ParsedResponse(
                        http_status,
                        "Error" if http_status >= 500 else "OK",
                        {},
                        body,
                    )

            result = await check.confirm(finding, ConfirmFake())
            assert result is expected, f"confirm() with {label} response returned {result!r} for {original_url!r}"
            assert len(calls) == 1, (
                f"confirm() must send a single extra request, got {len(calls)}: {[c.url for c in calls]!r}"
            )
            parsed = urlparse(calls[0].url)
            assert parsed.scheme == "https", (
                f"confirm() dropped the https scheme: {calls[0].url!r} (expected https for {original_url!r})"
            )
            assert parsed.hostname == "target", f"confirm() changed the host: {calls[0].url!r}"
            if expected_port is None:
                assert parsed.port in (None, 443), f"confirm() changed the default https port: {calls[0].url!r}"
            else:
                assert parsed.port == expected_port, f"confirm() changed the https port: {calls[0].url!r}"
            assert parsed.path == "/item", f"confirm() changed the path: {calls[0].url!r}"
            assert "id=" in parsed.query, f"confirm() lost the injected parameter: {calls[0].url!r}"


async def test_sqli_boolean_confirm_rejects_unchanged_page() -> None:
    """SQLi boolean confirm must verify the TRUE/FALSE difference, not just a non-empty body."""
    from urllib.parse import unquote_plus

    from pentool.modules.scanner.checks.sqli import SQLiCheck

    base_body = "A" * 200
    baseline_url = "https://target/item?id=1"

    def make_bool_client(mode: str):
        calls: list = []

        class BoolFake:
            async def send(self, request):
                calls.append(request)
                raw = unquote_plus((request.url or "") + " " + (request.body or ""))
                low = raw.lower()
                if request.url == baseline_url:
                    return ParsedResponse(200, "OK", {}, base_body)
                is_true = any(
                    token in low
                    for token in (
                        "and 1=1",
                        "and '1'='1",
                        'and "1"="1',
                        "or 1=1",
                        "or '1'='1",
                        'or "1"="1',
                    )
                )
                is_false = any(
                    token in low
                    for token in (
                        "and 1=2",
                        "and '1'='2",
                        'and "1"="2',
                        "or 1=2",
                        "or '1'='2",
                        'or "1"="2',
                    )
                )
                if is_true:
                    return ParsedResponse(200, "OK", {}, base_body if mode == "same" else base_body + "X" * 80)
                if is_false:
                    return ParsedResponse(200, "OK", {}, base_body if mode == "same" else "short")
                return ParsedResponse(200, "OK", {}, base_body)

        return BoolFake(), calls

    scan_client, _scan_calls = make_bool_client("diff")
    check = SQLiCheck()
    findings = await check.scan(_req(baseline_url), None, scan_client)
    boolean_findings = [f for f in findings if f.type == "sqli" and "Boolean" in f.name]
    assert boolean_findings, (
        f"the boolean-blind SQLi finding was not produced: {[(f.name, f.severity) for f in findings]!r}"
    )
    finding = boolean_findings[0]

    same_client, same_calls = make_bool_client("same")
    same_result = await check.confirm(finding, same_client)
    assert same_result is False, (
        "boolean confirm() returned True when the TRUE and FALSE probes return the same page body"
    )
    assert 1 <= len(same_calls) <= 4, (
        f"boolean confirm() sent {len(same_calls)} requests (expected a single bounded confirmation, no storm)"
    )
    assert all(urlparse(call.url).scheme == "https" for call in same_calls), (
        f"boolean confirm() dropped the https scheme: {[c.url for c in same_calls]!r}"
    )

    diff_client, diff_calls = make_bool_client("diff")
    diff_result = await check.confirm(finding, diff_client)
    assert diff_result is True, "boolean confirm() returned False for a stable TRUE/FALSE body difference"
    assert 1 <= len(diff_calls) <= 4, (
        f"boolean confirm() sent {len(diff_calls)} requests (expected a single bounded confirmation, no storm)"
    )
    assert all(urlparse(call.url).scheme == "https" for call in diff_calls), (
        f"boolean confirm() dropped the https scheme: {[c.url for c in diff_calls]!r}"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Cycle-4 review regressions: boolean confirm for POST/JSON points, unconstructable
# FALSE probe heuristic, GraphQL per-probe exception isolation and class metadata
# ══════════════════════════════════════════════════════════════════════════════

_SQL_BOOL_TRUE_TOKENS = (
    "and 1=1",
    "and '1'='1",
    'and "1"="1',
    "or 1=1",
    "or '1'='1",
    'or "1"="1',
)
_SQL_BOOL_FALSE_TOKENS = (
    "and 1=2",
    "and '1'='2",
    'and "1"="2',
    "or 1=2",
    "or '1'='2",
    'or "1"="2',
)


def _sql_body_text(kind: str, request) -> str:
    """Return the unencoded payload text carried by a POST form or JSON request body."""
    body = request.body or ""
    if kind == "post":
        return unquote_plus(body)
    try:
        parsed = json.loads(body)
    except ValueError:
        return body
    if isinstance(parsed, dict):
        return " ".join(str(value) for value in parsed.values())
    return str(parsed)


def _sql_body_polarity(kind: str, request) -> tuple[bool, bool]:
    low = _sql_body_text(kind, request).lower()
    is_true = any(token in low for token in _SQL_BOOL_TRUE_TOKENS)
    is_false = any(token in low for token in _SQL_BOOL_FALSE_TOKENS)
    return is_true, is_false


def _sql_boolean_post_json_client(kind: str, mode: str):
    """Fake client for POST-form/JSON boolean-blind probes: TRUE/FALSE responses differ or match."""
    base_body = "A" * 200
    original_body = (
        "username=alice&password=secret"  # pragma: allowlist secret
        if kind == "post"
        else '{"username": "alice", "password": "secret"}'  # pragma: allowlist secret
    )
    calls: list = []

    class Fake:
        async def send(self, request):
            calls.append(request)
            if (request.body or "") == original_body:
                return ParsedResponse(200, "OK", {}, base_body)
            is_true, is_false = _sql_body_polarity(kind, request)
            if is_true:
                return ParsedResponse(200, "OK", {}, base_body if mode == "same" else base_body + "X" * 80)
            if is_false:
                return ParsedResponse(200, "OK", {}, base_body if mode == "same" else "short")
            return ParsedResponse(200, "OK", {}, base_body)

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, base_body)

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, base_body)

    return Fake(), calls


async def test_sqli_boolean_confirm_post_and_json() -> None:
    """Boolean confirm builds a real FALSE probe for POST-form and JSON points and keeps confirmed findings."""
    from pentool.modules.scanner.checks.sqli import SQLiCheck
    from pentool.modules.scanner.engine import ScanEngine

    cases = [
        (
            "post",
            _req(
                "https://target/login",
                method="POST",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                body="username=alice&password=secret",
            ),
        ),
        (
            "json",
            _req(
                "https://target/api",
                method="POST",
                headers={"Content-Type": "application/json"},
                body='{"username": "alice", "password": "secret"}',  # pragma: allowlist secret
            ),
        ),
    ]

    for kind, req in cases:
        scan_client, _scan_calls = _sql_boolean_post_json_client(kind, "diff")
        check = SQLiCheck()
        findings = await check.scan(req, None, scan_client)
        boolean_findings = [
            f for f in findings if f.type == "sqli" and "Boolean" in f.name and f.parameter == "username"
        ]
        assert boolean_findings, (
            f"the {kind} boolean-blind SQLi finding was not produced: {[(f.name, f.parameter) for f in findings]!r}"
        )
        finding = boolean_findings[0]

        diff_client, diff_calls = _sql_boolean_post_json_client(kind, "diff")
        diff_result = await check.confirm(copy.deepcopy(finding), diff_client)
        assert diff_result is True, (
            f"boolean confirm() on a {kind} point returned {diff_result!r} for stable differing TRUE/FALSE responses"
        )
        assert 1 <= len(diff_calls) <= 3, (
            f"boolean confirm() on a {kind} point sent {len(diff_calls)} requests (expected <= 3, no storm)"
        )
        assert all(urlparse(call.url).scheme == "https" for call in diff_calls), (
            f"boolean confirm() on a {kind} point dropped the https scheme: {[c.url for c in diff_calls]!r}"
        )
        diff_polarities = [_sql_body_polarity(kind, call) for call in diff_calls]
        assert any(is_true and not is_false for is_true, is_false in diff_polarities), (
            f"boolean confirm() on a {kind} point never sent the TRUE probe: {[c.body for c in diff_calls]!r}"
        )
        assert any(is_false and not is_true for is_true, is_false in diff_polarities), (
            f"boolean confirm() on a {kind} point never sent a differing FALSE probe: {[c.body for c in diff_calls]!r}"
        )
        assert len({(call.body or "") for call in diff_calls}) >= 2, (
            f"boolean confirm() on a {kind} point sent identical request bodies for TRUE and FALSE"
        )

        same_client, same_calls = _sql_boolean_post_json_client(kind, "same")
        same_result = await check.confirm(copy.deepcopy(finding), same_client)
        assert same_result is False, (
            f"boolean confirm() on a {kind} point returned True for identical TRUE/FALSE response bodies"
        )
        assert 1 <= len(same_calls) <= 3, (
            f"boolean confirm() on a {kind} point sent {len(same_calls)} requests on the same-body case"
        )
        same_polarities = [_sql_body_polarity(kind, call) for call in same_calls]
        assert any(is_true and not is_false for is_true, is_false in same_polarities) and any(
            is_false and not is_true for is_true, is_false in same_polarities
        ), (
            f"boolean confirm() on a {kind} point did not test both TRUE and FALSE probes: {[c.body for c in same_calls]!r}"
        )

        engine_client, _engine_calls = _sql_boolean_post_json_client(kind, "diff")
        engine = ScanEngine(db_path=":memory:", http_client=engine_client)
        engine.register_check(SQLiCheck())
        try:
            engine_findings = await engine.run_active_on_requests(seed_requests=[req], check_names=["sqli"])
        finally:
            await engine.close()
        kept = [f for f in engine_findings if f.type == "sqli" and "Boolean" in f.name]
        assert kept, (
            f"the engine dropped the genuine boolean-blind finding on a {kind} point after confirm: "
            f"{[(f.name, f.severity, f.parameter) for f in engine_findings]!r}"
        )


def _unconstructable_boolean_finding():
    from pentool.modules.scanner.base import Finding

    return Finding(
        type="sqli",
        name="SQL Injection Boolean Blind (GET)",
        url="https://target/item?id=1",
        severity="high",
        parameter="hdr",
        payload="TRUE: 1 AND 1=1 / FALSE: 1 AND 1=2",
        evidence="baseline=200b TRUE=280b FALSE=5b Δ=98%",
        request_raw="GET /item?id=1 HTTP/1.1\r\nHost: target\r\n\r\n",
        response_raw="A" * 200,
    )


def _unconstructable_confirm_client():
    calls: list = []

    class Fake:
        async def send(self, request):
            calls.append(request)
            return ParsedResponse(200, "OK", {}, "A" * 200)

        async def get(self, url, headers=None):
            return ParsedResponse(200, "OK", {}, "A" * 200)

        async def post(self, url, body="", headers=None):
            return ParsedResponse(200, "OK", {}, "A" * 200)

    return Fake(), calls


async def test_sqli_boolean_confirm_unconstructable_marks_heuristic() -> None:
    """When the FALSE probe cannot be built, confirm keeps the finding as unverified instead of dropping it."""
    from pentool.modules.scanner.base import BaseCheck
    from pentool.modules.scanner.checks.sqli import SQLiCheck
    from pentool.modules.scanner.engine import ScanEngine

    check = SQLiCheck()
    finding = _unconstructable_boolean_finding()
    fake_client, calls = _unconstructable_confirm_client()
    result = await check.confirm(finding, fake_client)
    assert result is True, (
        f"confirm() returned {result!r} when the FALSE probe cannot be constructed; it must keep the finding"
    )
    assert 1 <= len(calls) <= 4, (
        f"unconstructable boolean confirm() sent {len(calls)} requests (expected a bounded check, no storm)"
    )
    marker_text = " ".join(
        [
            finding.name or "",
            finding.evidence or "",
            finding.description or "",
            *(getattr(finding, "tags", []) or []),
        ]
    ).lower()
    assert finding.severity == "medium", (
        f"the unconstructable boolean finding must be downgraded to medium: {finding.severity!r}"
    )
    assert "unverified boolean" in marker_text, (
        f"the unconstructable boolean finding must be marked '(unverified boolean)': {marker_text!r}"
    )

    class StubCheck(BaseCheck):
        name = "sql_boolean_stub"
        description = "stub for unconstructable boolean confirm"
        severity = "high"
        passive = False
        uses_scan_pipeline = True
        uses_analyze_api = False
        needs_verification = True

        def __init__(self) -> None:
            self.confirm_calls: list = []

        async def scan(self, request, response, http_client, **kwargs):
            return [_unconstructable_boolean_finding()]

        async def confirm(self, confirmed_finding, http_client=None):
            self.confirm_calls.append(confirmed_finding)
            confirm_client, _calls = _unconstructable_confirm_client()
            return await SQLiCheck().confirm(confirmed_finding, confirm_client)

    stub = StubCheck()
    engine_client, _engine_calls = _unconstructable_confirm_client()
    engine = ScanEngine(db_path=":memory:", http_client=engine_client)
    engine.register_check(stub)
    try:
        engine_findings = await engine.run_active_on_requests(
            seed_requests=[_req("https://target/item?id=1")], check_names=["sql_boolean_stub"]
        )
    finally:
        await engine.close()
    assert stub.confirm_calls, "the engine never called confirm() for the boolean stub"
    kept = [f for f in engine_findings if f.type == "sqli" and "Boolean" in f.name]
    assert kept, (
        f"the engine dropped the unconstructable boolean finding instead of keeping it: "
        f"{[(f.name, f.severity) for f in engine_findings]!r}"
    )


async def test_graphql_probe_failure_isolation() -> None:
    """A failing introspection/suggestion probe must not stop the GraphQL SQLi probe from running."""
    import logging

    from pentool.modules.scanner.checks.graphql import GraphQLCheck
    from pentool.modules.scanner.engine import ScanEngine

    req = _graphql_seed()
    db_error = _graphql_db_error_body()

    def make_client(fail_probe: str):
        sent: list[str] = []

        class Fake:
            async def send(self, request):
                body = request.body or ""
                sent.append(body)
                if fail_probe == "introspection" and "__schema" in body:
                    raise RuntimeError("introspection transport error")
                if fail_probe == "suggestion" and "passwrd" in body:
                    raise RuntimeError("suggestion transport error")
                if "__schema" in body or "passwrd" in body:
                    return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')
                if "'" in body or " OR " in body.upper() or "user(" in body:
                    return ParsedResponse(200, "OK", {}, db_error)
                return ParsedResponse(200, "OK", {}, '{"data":{"users":[]}}')

            async def get(self, url, headers=None):
                return ParsedResponse(200, "OK", {}, "hello")

            async def post(self, url, body="", headers=None):
                return ParsedResponse(200, "OK", {}, "hello")

        return Fake(), sent

    class _WarningCollector(logging.Handler):
        def __init__(self) -> None:
            super().__init__(level=logging.WARNING)
            self.records: list[logging.LogRecord] = []

        def emit(self, record: logging.LogRecord) -> None:
            if record.levelno >= logging.WARNING and (
                record.name.startswith("pentool.modules.scanner")
                or record.name.startswith("pentool.services.scan_service")
            ):
                self.records.append(record)

    for fail_probe in ("introspection", "suggestion"):
        client, sent = make_client(fail_probe)
        try:
            findings = await GraphQLCheck().scan(req, None, client)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(
                f"GraphQLCheck.scan propagated the {fail_probe} probe failure: {type(exc).__name__}: {exc}"
            ) from exc
        sql_findings = [f for f in findings if f.type == "graphql" and "SQL Injection" in f.name]
        assert len(sql_findings) == 1 and sql_findings[0].severity == "high", (
            f"the SQLi probe did not run after a {fail_probe} failure: "
            f"{[(f.name, f.severity) for f in findings]!r}; sent={[b[:120] for b in sent]!r}"
        )
        assert any("'" in body or " OR " in body.upper() or "user(" in body for body in sent), (
            f"the SQLi probe request was not sent after a {fail_probe} failure: {[b[:120] for b in sent]!r}"
        )

        engine_client, _engine_sent = make_client(fail_probe)
        collector = _WarningCollector()
        root_logger = logging.getLogger()
        root_logger.addHandler(collector)
        engine = ScanEngine(db_path=":memory:", http_client=engine_client)
        engine.register_check(GraphQLCheck())
        try:
            engine_findings = await engine.run_active_on_requests(seed_requests=[req], check_names=["graphql"])
        finally:
            await engine.close()
            root_logger.removeHandler(collector)
        engine_sql = [
            f for f in engine_findings if f.type == "graphql" and "SQL Injection" in f.name and f.severity == "high"
        ]
        assert engine_sql, (
            f"the engine lost the GraphQL SQLi finding after a {fail_probe} failure: "
            f"{[(f.name, f.severity) for f in engine_findings]!r}"
        )
        cascade = [
            record
            for record in collector.records
            if "transport error" in record.getMessage().lower() or "graphql" in record.getMessage().lower()
        ]
        assert cascade == [], (
            f"the isolated {fail_probe} failure produced an engine WARNING cascade: "
            f"{[(r.levelname, r.getMessage()) for r in cascade]!r}"
        )


def test_graphql_check_metadata_class_attrs() -> None:
    """GraphQLCheck restores its medium/CWE-285/T1190 metadata for the check registry."""
    from pentool.modules.scanner.checks.graphql import GraphQLCheck

    check = GraphQLCheck()
    assert check.severity == "medium", f"GraphQLCheck severity must be medium: {check.severity!r}"
    assert check.cwe == "CWE-285", f"GraphQLCheck cwe must be CWE-285: {check.cwe!r}"
    assert getattr(check, "mitre_attack", "") == "T1190", (
        f"GraphQLCheck mitre_attack must be T1190: {getattr(check, 'mitre_attack', 'MISSING')!r}"
    )
    assert GraphQLCheck.severity == "medium"
    assert GraphQLCheck.cwe == "CWE-285"
    assert getattr(GraphQLCheck, "mitre_attack", "") == "T1190"
