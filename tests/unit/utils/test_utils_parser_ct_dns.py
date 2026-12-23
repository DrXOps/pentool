"""Unit tests: utils/parser.py edge cases, certificate_transparency client and dns_resolver.

No network or DNS queries: HTTP sessions and DNS resolvers are in-memory fakes;
parser tests exercise pure string transformations.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import types

import aiohttp
import pytest

from pentool.utils import certificate_transparency as ct
from pentool.utils import dns_resolver as dns_mod
from pentool.utils.dns_resolver import DnsRecord, DnsResolver, DnsResult, get_shared_resolver
from pentool.utils.parser import (
    ParsedRequest,
    ParsedResponse,
    build_http_request,
    build_http_response,
    parse_http_request,
    parse_http_response,
    response_raw_from_parsed,
)

# ── parser ────────────────────────────────────────────────────────────────────


def test_parse_http_request_lf_only_headers_and_urls():
    req = parse_http_request("GET /path HTTP/1.1\nHost: example.com\nX-A: 1\n\nbody")
    assert req.method == "GET"
    assert req.url == "http://example.com/path"
    assert req.headers == {"Host": "example.com", "X-A": "1"}
    assert req.body == "body"

    https_req = parse_http_request("POST /x HTTP/1.1\nHost: example.com:443\n\n")
    assert https_req.url == "https://example.com:443/x"

    forwarded = parse_http_request("GET / HTTP/1.1\nHost: a.test\nX-Forwarded-Proto: https\n\n")
    assert forwarded.url == "https://a.test/"

    absolute = parse_http_request("GET https://other.test/a HTTP/1.1\nHost: ignored\n\n")
    assert absolute.url == "https://other.test/a"

    no_host = parse_http_request("GET /only HTTP/1.1\n\n")
    assert no_host.url == "/only"
    assert no_host.body == ""

    headers_only = parse_http_request("GET / HTTP/1.1\nBadHeader\nX: 1")
    assert headers_only.headers == {"X": "1"}
    assert headers_only.body == ""


def test_parse_http_request_errors():
    with pytest.raises(ValueError, match="Empty HTTP request"):
        parse_http_request("")
    with pytest.raises(ValueError, match="Empty HTTP request"):
        parse_http_request("   \n  ")
    with pytest.raises(ValueError, match="Invalid request line"):
        parse_http_request("GARBAGE")


def test_parse_http_response_lf_only_and_errors():
    resp = parse_http_response("HTTP/1.1 200 OK\nX-A: 1\n\nbody")
    assert resp.status == 200
    assert resp.reason == "OK"
    assert resp.headers == {"X-A": "1"}
    assert resp.body == "body"

    no_reason = parse_http_response("HTTP/1.0 404\r\n\r\n")
    assert no_reason.status == 404
    assert no_reason.reason == ""
    assert no_reason.body == ""

    no_body = parse_http_response("HTTP/1.1 204 No Content\nX: 1")
    assert no_body.status == 204
    assert no_body.body == ""
    assert no_body.headers == {"X": "1"}
    assert parse_http_response("HTTP/1.1 200 OK\n\n").body == ""

    with pytest.raises(ValueError, match="Empty HTTP response"):
        parse_http_response("")
    with pytest.raises(ValueError, match="Empty HTTP response"):
        parse_http_response("  \n ")
    with pytest.raises(ValueError, match="Invalid status line"):
        parse_http_response("BROKEN")
    with pytest.raises(ValueError, match="Invalid status code"):
        parse_http_response("HTTP/1.1 abc OK")


def test_build_http_request_and_response():
    req = ParsedRequest(method="POST", url="https://example.com/api", headers={"X-Custom": "1"}, body="a=1")
    raw = build_http_request(req)
    assert raw.startswith("POST /api HTTP/1.1\r\n")
    assert "Host: example.com\r\n" in raw
    assert "X-Custom: 1\r\n" in raw
    assert "User-Agent: Mozilla/5.0" in raw
    assert "Accept: text/html" in raw
    assert "Accept-Language: en-US" in raw
    assert "Connection: close" in raw
    assert raw.endswith("\r\n\r\na=1")

    full_headers = ParsedRequest(
        method="GET",
        url="https://example.com",
        headers={
            "host": "example.com",
            "user-agent": "ua",
            "accept": "a",
            "accept-language": "en",
            "connection": "keep-alive",
        },
        body="",
    )
    raw2 = build_http_request(full_headers)
    assert "Host: example.com" not in raw2  # lowercase host counts as present
    assert "User-Agent: Mozilla" not in raw2
    assert "Accept: text/html" not in raw2
    assert "Connection: close" not in raw2
    assert raw2.endswith("\r\n\r\n")

    no_host = ParsedRequest(method="GET", url="/relative")
    assert "Host:" not in build_http_request(no_host)

    resp = ParsedResponse(status=200, reason="OK", headers={"X": "1"}, body="data")
    built = build_http_response(resp)
    assert built == "HTTP/1.1 200 OK\r\nX: 1\r\n\r\ndata"
    assert build_http_response(ParsedResponse(status=204, reason="No Content")) == "HTTP/1.1 204 No Content\r\n\r\n"


def test_response_raw_from_parsed_variants():
    text = response_raw_from_parsed(ParsedResponse(status=200, reason="OK", headers={"A": "b"}, body="héllo"))
    assert text.startswith("HTTP/1.1 200 OK\r\nA: b\r\n\r\n")
    assert text.endswith("héllo")

    raw_bytes = response_raw_from_parsed(
        ParsedResponse(status=201, reason="", headers={}, body="ignored", _raw_body=b"raw-bytes", http_version="HTTP/2")
    )
    assert raw_bytes == "HTTP/2 201\r\n\r\nraw-bytes"

    str_raw = response_raw_from_parsed(ParsedResponse(status=202, reason="", body="text", _raw_body="str-raw"))
    assert str_raw == "HTTP/1.1 202\r\n\r\nstr-raw"

    empty = response_raw_from_parsed(ParsedResponse(status=204, reason=""))
    assert empty == "HTTP/1.1 204\r\n\r\n"


# ── certificate_transparency ─────────────────────────────────────────────────


class _FakeResp:
    def __init__(self, status=200, text="", headers=None, request_info=None, history=None):
        self.status = status
        self._text = text
        self.headers = headers or {}
        self.request_info = request_info or types.SimpleNamespace(real_url="https://example.com/")
        self.history = history or []

    async def text(self):
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.closed = False
        self.urls = []
        self.closed_called = False

    def get(self, url):
        self.urls.append(url)
        result = self.handler(url, len(self.urls))
        if isinstance(result, Exception):
            raise result
        return result

    async def close(self):
        self.closed = True
        self.closed_called = True


def _client(handler, **kwargs) -> tuple[ct.CertTransparencyClient, _FakeSession]:
    session = _FakeSession(handler)
    client = ct.CertTransparencyClient(session=session, rate_limit=0, retries=1, **kwargs)
    return client, session


def test_describe_and_constructor():
    assert ct._describe(RuntimeError("")) == "RuntimeError"
    assert ct._describe(ValueError("bad")) == "ValueError: bad"
    client = ct.CertTransparencyClient(rate_limit=10)
    assert client._min_interval == pytest.approx(6.0)
    assert ct.CertTransparencyClient(rate_limit=0)._min_interval == 0.0


@pytest.mark.asyncio
async def test_get_subdomains_filters_wildcards_and_domains():
    crt_data = json.dumps(
        [
            {"name_value": "www.example.com\n*.admin.example.com\nEXAMPLE.COM\nevil.test\n"},
            {"name_value": ""},
            {"name_value": "dup.example.com\ndup.example.com\n"},
        ]
    )
    handler = lambda url, n: _FakeResp(200, text=crt_data) if "crt.sh" in url else _FakeResp(404)
    client, session = _client(handler)
    subs = await client.get_subdomains("example.com")
    assert subs == ["admin.example.com", "dup.example.com", "example.com", "www.example.com"]
    assert session.urls and "crt.sh" in session.urls[0]

    detailed = await client.get_subdomains_detailed("example.com")
    assert detailed.cert_count == 3
    assert detailed.error is None


@pytest.mark.asyncio
async def test_empty_crt_falls_back_to_certspotter():
    certspotter_payload = json.dumps(
        [
            {"dns_names": ["*.api.example.com", "example.com", ""]},
            "bad-entry",
            {"dns_names": "not-a-list"},
        ]
    )

    def handler(url, n):
        if "crt.sh" in url:
            return _FakeResp(200, text="[]")
        assert "certspotter" in url
        return _FakeResp(200, text=certspotter_payload)

    client, session = _client(handler)
    result = await client.get_subdomains_detailed("example.com")
    assert result.subdomains == {"api.example.com", "example.com"}
    assert result.error is None
    assert len(session.urls) == 2


@pytest.mark.asyncio
async def test_transient_retry_succeeds(monkeypatch):
    sleeps = []

    async def _sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(ct.asyncio, "sleep", _sleep)
    crt_data = json.dumps([{"name_value": "a.example.com"}])

    def handler(url, n):
        if "crt.sh" in url:
            return _FakeResp(502, text="") if n == 1 else _FakeResp(200, text=crt_data)
        return _FakeResp(404)

    session = _FakeSession(handler)
    client = ct.CertTransparencyClient(session=session, rate_limit=0, retries=2)
    result = await client.get_subdomains_detailed("example.com")
    assert result.subdomains == {"a.example.com"}
    assert result.error is None
    assert sleeps == [2.0]


@pytest.mark.asyncio
async def test_timeout_retries_then_fallback_failure(monkeypatch):
    sleeps = []

    async def _sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(ct.asyncio, "sleep", _sleep)

    def handler(url, n):
        if "crt.sh" in url:
            return asyncio.TimeoutError()
        return aiohttp.ClientError("certspotter down")

    session = _FakeSession(handler)
    client = ct.CertTransparencyClient(session=session, rate_limit=0, retries=2)
    result = await client.get_subdomains_detailed("example.com")
    assert result.subdomains == set()
    assert result.error == "TimeoutError"
    assert sleeps == [2.0]
    assert len(session.urls) == 3  # two crt.sh attempts + certspotter


@pytest.mark.asyncio
async def test_transient_exhausted_then_fallback_success_and_failure_errors(monkeypatch):
    async def _sleep(delay):
        return None

    monkeypatch.setattr(ct.asyncio, "sleep", _sleep)
    good_certspotter = json.dumps([{"dns_names": ["sub.example.com"]}])

    def handler_ok(url, n):
        if "crt.sh" in url:
            return _FakeResp(500, text="")
        return _FakeResp(200, text=good_certspotter)

    client, _ = _client(handler_ok)
    result = await client.get_subdomains_detailed("example.com")
    assert result.subdomains == {"sub.example.com"}
    assert result.error is None

    def handler_fallback_fail(url, n):
        if "crt.sh" in url:
            return _FakeResp(500, text="")
        return aiohttp.ClientError("still down")

    client2, _ = _client(handler_fallback_fail)
    result2 = await client2.get_subdomains_detailed("example.com")
    assert result2.error == "HTTP 500"

    def handler_fallback_unexpected(url, n):
        if "crt.sh" in url:
            return _FakeResp(200, text="[]")
        return RuntimeError("unexpected fallback bug")

    client3, _ = _client(handler_fallback_unexpected)
    result3 = await client3.get_subdomains_detailed("example.com")
    assert result3.subdomains == set()
    assert result3.error is None

    def handler_fallback_client_error(url, n):
        if "crt.sh" in url:
            return _FakeResp(200, text="[]")
        return aiohttp.ClientError("down")

    client4, _ = _client(handler_fallback_client_error)
    result4 = await client4.get_subdomains_detailed("example.com")
    assert result4.subdomains == set()
    assert result4.error == "ClientError: down"


@pytest.mark.asyncio
async def test_crt_non_200_and_empty_json_and_unexpected_errors(monkeypatch):
    client, session = _client(lambda url, n: _FakeResp(404, text="not found"))
    result = await client.get_subdomains_detailed("example.com")
    assert result.error == "empty response"
    assert len(session.urls) == 1  # no fallback for a plain 404

    client2, session2 = _client(lambda url, n: _FakeResp(200, text="not-json"))
    result2 = await client2.get_subdomains_detailed("example.com")
    assert result2.error == "empty response"

    # JSONDecodeError raised out of _fetch is not retried.
    client3, _ = _client(lambda url, n: _FakeResp(200, text="[]"))

    async def _bad_fetch(domain):
        raise json.JSONDecodeError("bad", "doc", 0)

    monkeypatch.setattr(client3, "_fetch", _bad_fetch)
    result3 = await client3.get_subdomains_detailed("example.com")
    assert result3.error.startswith("JSON decode:")

    # Unexpected (non-HTTP) error is reported by type name with no retry.
    client4, _ = _client(lambda url, n: _FakeResp(200, text="[]"))

    async def _weird_fetch(domain):
        raise RuntimeError("weird")

    monkeypatch.setattr(client4, "_fetch", _weird_fetch)
    result4 = await client4.get_subdomains_detailed("example.com")
    assert result4.error == "RuntimeError: weird"


@pytest.mark.asyncio
async def test_certspotter_non_json_non_200_and_no_records():
    def handler_non_json(url, n):
        if "crt.sh" in url:
            return _FakeResp(200, text="[]")
        return _FakeResp(200, text="not-json")

    client, _ = _client(handler_non_json)
    result = await client.get_subdomains_detailed("example.com")
    assert result.subdomains == set()
    assert result.error is None

    # 500 from certspotter turns into a ClientResponseError -> error set.
    def handler_500(url, n):
        if "crt.sh" in url:
            return _FakeResp(200, text="[]")
        return _FakeResp(500, text="oops", headers={"X": "1"})

    client2, _ = _client(handler_500)
    result2 = await client2.get_subdomains_detailed("example.com")
    assert result2.subdomains == set()
    assert result2.error and "certspotter error" in result2.error


@pytest.mark.asyncio
async def test_throttle_and_session_lifecycle(monkeypatch):
    sleeps = []

    async def _sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(ct.asyncio, "sleep", _sleep)
    client = ct.CertTransparencyClient(session=_FakeSession(lambda url, n: _FakeResp(200, text="[]")), rate_limit=60)
    monkeypatch.setattr(ct.time, "monotonic", lambda: 100.0)
    client._last_request_time = 100.0
    await client._throttle()
    assert sleeps == [pytest.approx(1.0)]
    assert client._last_request_time == 100.0

    # Zero interval skips sleeping entirely.
    sleeps.clear()
    client._min_interval = 0.0
    await client._throttle()
    assert sleeps == []

    # _ensure_session creates a session when none exists; close() closes owned sessions.
    created = []

    class _CreatedSession(_FakeSession):
        def __init__(self, **kwargs):
            super().__init__(lambda url, n: _FakeResp(200, text="[]"))
            self.kwargs = kwargs
            created.append(self)

    monkeypatch.setattr(ct.aiohttp, "ClientSession", _CreatedSession)
    owned = ct.CertTransparencyClient(rate_limit=0)
    session = await owned._ensure_session()
    assert session is created[0]
    assert session.kwargs["headers"] == {"User-Agent": "pentool-recon/1.0"}
    await owned.close()
    assert session.closed_called is True
    assert owned._session is None

    # Shared open session is reused; closed shared session gets replaced.
    shared = _FakeSession(lambda url, n: _FakeResp(200, text="[]"))
    client_shared = ct.CertTransparencyClient(session=shared, rate_limit=0)
    assert await client_shared._ensure_session() is shared
    await client_shared.close()
    assert shared.closed_called is False

    shared.closed = True
    replacement = await client_shared._ensure_session()
    assert replacement is not shared
    assert shared.closed_called is False


# ── dns_resolver ──────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _reset_shared_resolver(monkeypatch):
    monkeypatch.setattr(dns_mod, "_shared_resolver", None)


def _install_fake_aiodns(monkeypatch, mapping, calls):
    class _FakeResolver:
        def __init__(self, timeout=0):
            self.timeout = timeout

        async def query(self, host, qtype):
            calls.append((host, qtype))
            value = mapping.get(qtype)
            if isinstance(value, Exception):
                raise value
            return value if value is not None else []

    mod = types.ModuleType("aiodns")
    mod.DNSResolver = _FakeResolver
    monkeypatch.setitem(sys.modules, "aiodns", mod)


@pytest.mark.asyncio
async def test_dns_resolve_aiodns_full_and_partial(monkeypatch):
    calls = []
    mapping = {
        "A": [types.SimpleNamespace(host="1.2.3.4", ttl=60)],
        "AAAA": [types.SimpleNamespace(host="::1", ttl=30)],
        "CNAME": [types.SimpleNamespace(host="alias.example.com")],
        "MX": [types.SimpleNamespace(host="mail.example.com"), types.SimpleNamespace(host="")],
    }
    _install_fake_aiodns(monkeypatch, mapping, calls)
    resolver = DnsResolver(cache_ttl=60, timeout=2)
    result = await resolver.resolve("  Example.COM ")
    assert result.host == "example.com"
    assert result.a_records == [DnsRecord("example.com", "A", "1.2.3.4", 60)]
    assert result.aaaa_records == [DnsRecord("example.com", "AAAA", "::1", 30)]
    assert result.cname == "alias.example.com"
    assert result.mx_records == ["mail.example.com"]
    assert result.first_ip == "1.2.3.4"
    assert result.all_ips == ["1.2.3.4", "::1"]
    assert result.error is None
    assert calls == [("example.com", "A"), ("example.com", "AAAA"), ("example.com", "CNAME"), ("example.com", "MX")]

    # Cached result avoids new queries; invalidate forces a refresh.
    calls.clear()
    assert await resolver.resolve("example.com") is result
    assert calls == []
    resolver.invalidate("EXAMPLE.COM ")
    await resolver.resolve("example.com")
    assert len(calls) == 4
    resolver.clear_cache()
    assert resolver._cache == {}

    # Partial aiodns result (only MX) is accepted without stdlib fallback.
    calls.clear()
    _install_fake_aiodns(monkeypatch, {"MX": [types.SimpleNamespace(host="mx.test")]}, calls)
    partial = await DnsResolver(cache_ttl=60).resolve("partial.test")
    assert partial.mx_records == ["mx.test"]
    assert partial.a_records == []
    assert partial.first_ip is None

    # Every query except MX raises -> each query has its own error branch, MX wins.
    calls.clear()
    _install_fake_aiodns(
        monkeypatch,
        {
            "A": RuntimeError("no A"),
            "AAAA": RuntimeError("no AAAA"),
            "CNAME": RuntimeError("no CNAME"),
            "MX": [types.SimpleNamespace(host="mx-only.test")],
        },
        calls,
    )
    partial2 = await DnsResolver(cache_ttl=60).resolve("partial2.test")
    assert partial2.mx_records == ["mx-only.test"]
    assert partial2.a_records == [] and partial2.aaaa_records == []
    assert partial2.cname is None

    # A succeeds while MX raises -> MX error branch is swallowed, A result wins.
    calls.clear()
    _install_fake_aiodns(
        monkeypatch,
        {"A": [types.SimpleNamespace(host="1.1.1.1")], "MX": RuntimeError("mx failed")},
        calls,
    )
    partial3 = await DnsResolver(cache_ttl=60).resolve("partial3.test")
    assert partial3.first_ip == "1.1.1.1"
    assert partial3.mx_records == []

    # All-empty aiodns falls back to stdlib.
    calls.clear()
    _install_fake_aiodns(monkeypatch, {}, calls)
    monkeypatch.setattr(
        dns_mod.socket,
        "getaddrinfo",
        lambda *a: [(socket.AF_INET, None, None, None, ("9.9.9.9", 0))],
    )
    fallback = await DnsResolver(cache_ttl=60).resolve("fallback.test")
    assert fallback.first_ip == "9.9.9.9"
    assert calls == [
        ("fallback.test", "A"),
        ("fallback.test", "AAAA"),
        ("fallback.test", "CNAME"),
        ("fallback.test", "MX"),
    ]


@pytest.mark.asyncio
async def test_dns_stdlib_import_error_dedup_timeout_and_gaierror(monkeypatch):
    # No aiodns installed -> ImportError path returns None and stdlib runs.
    monkeypatch.setitem(sys.modules, "aiodns", None)
    raw = [
        (socket.AF_INET, None, None, None, ("1.2.3.4", 0)),
        (socket.AF_INET, None, None, None, ("1.2.3.4", 0)),  # duplicate IP is skipped
        (socket.AF_INET6, None, None, None, ("2001:db8::1", 0, 0, 0)),
    ]
    monkeypatch.setattr(dns_mod.socket, "getaddrinfo", lambda *a: raw)
    resolver = DnsResolver(cache_ttl=60)
    result = await resolver.resolve("dedup.test")
    assert [r.value for r in result.a_records] == ["1.2.3.4"]
    assert [r.value for r in result.aaaa_records] == ["2001:db8::1"]
    assert result.a_records[0].type_ == "A"
    assert result.aaaa_records[0].type_ == "AAAA"

    expected = socket.gaierror("nxdomain")

    def _raise_gai(*args):
        raise expected

    monkeypatch.setattr(dns_mod.socket, "getaddrinfo", _raise_gai)
    failed = await DnsResolver(cache_ttl=60).resolve("nx.test")
    assert failed.error == str(expected)
    assert failed.a_records == []

    async def _timeout_wait_for(coro, timeout):
        coro.close()
        raise asyncio.TimeoutError()

    monkeypatch.setattr(dns_mod.asyncio, "wait_for", _timeout_wait_for)
    timed_out = await DnsResolver(cache_ttl=60, timeout=1.5).resolve("slow.test")
    assert timed_out.error == "timeout after 1.5s"


@pytest.mark.asyncio
async def test_dns_resolve_batch_and_shared_resolver(monkeypatch):
    resolver = DnsResolver()

    async def _fake_resolve(host):
        return DnsResult(host=host, a_records=[DnsRecord(host, "A", "10.0.0.1")])

    monkeypatch.setattr(resolver, "_resolve", _fake_resolve)
    batch = await resolver.resolve_batch(["A.test", "b.test", "c.test"], concurrency=2)
    assert set(batch) == {"A.test", "b.test", "c.test"}
    assert batch["b.test"].first_ip == "10.0.0.1"

    first = get_shared_resolver(cache_ttl=5, timeout=1)
    second = get_shared_resolver(cache_ttl=99, timeout=99)
    assert first is second
    assert first.cache_ttl == 5
    assert first.timeout == 1
