"""Unit tests: utils/http_client.py remaining branches and utils/logging.py.

All network/session IO is faked; no real aiohttp session, sockets or DNS lookups.
"""

from __future__ import annotations

import logging
import socket

import pytest

from pentool.utils import custom_headers
from pentool.utils import http_client as hc_mod
from pentool.utils.http_client import HTTPClient, clear_dns_override, get_dns_overrides, set_dns_override
from pentool.utils.logging import _NamedLogger
from pentool.utils.parser import ParsedRequest


@pytest.fixture(autouse=True)
def _clean_dns_and_custom_headers():
    clear_dns_override()
    custom_headers.set_headers(None)
    yield
    clear_dns_override()
    custom_headers.set_headers(None)


class _FakeResp:
    def __init__(self, status=200, body=b"ok", headers=None, reason="OK", charset="utf-8"):
        self.status = status
        self._body = body
        self.headers = headers or {}
        self.reason = reason
        self.charset = charset

    async def read(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, resp=None, closed=False):
        self.resp = resp or _FakeResp()
        self.closed = closed
        self.close_calls = 0
        self.request_args = []

    def request(self, method, url, **kwargs):
        self.request_args.append((method, url, kwargs))
        return self.resp

    async def close(self):
        self.close_calls += 1
        self.closed = True


# ── DNS override helpers ──────────────────────────────────────────────────────


def test_dns_override_set_get_clear_and_expiry(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr("time.monotonic", lambda: clock["now"])
    set_dns_override(" Example.COM ", "10.0.0.1", ttl=50)
    assert get_dns_overrides() == {"example.com": "10.0.0.1"}

    clock["now"] = 160.0  # expired
    assert get_dns_overrides() == {}
    assert "example.com" not in hc_mod._DNS_OVERRIDE

    set_dns_override("a.test", "1.1.1.1")
    set_dns_override("b.test", "2.2.2.2")
    clear_dns_override("A.TEST")
    assert get_dns_overrides() == {"b.test": "2.2.2.2"}
    clear_dns_override()
    assert get_dns_overrides() == {}


@pytest.mark.asyncio
async def test_override_resolver_override_expired_and_fallback(monkeypatch):
    fallback_calls = []
    fallback_closed = []

    class _FakeDefault:
        async def resolve(self, host, port, family):
            fallback_calls.append((host, port, family))
            return [{"host": "9.9.9.9"}]

        async def close(self):
            fallback_closed.append(True)

    monkeypatch.setattr(hc_mod.aiohttp, "AsyncResolver", _FakeDefault)
    clock = {"now": 10.0}
    monkeypatch.setattr("time.monotonic", lambda: clock["now"])
    resolver = hc_mod._OverrideResolver()

    set_dns_override("example.com", "203.0.113.1", ttl=30)
    records = await resolver.resolve("Example.COM", 443, socket.AF_INET)
    assert records == [
        {
            "hostname": "Example.COM",
            "host": "203.0.113.1",
            "port": 443,
            "family": socket.AF_INET,
            "proto": 6,
            "flags": socket.AI_NUMERICHOST,
        }
    ]

    clock["now"] = 100.0  # override expired -> removed and default resolver used
    await resolver.resolve("example.com", 80, socket.AF_INET)
    assert "example.com" not in hc_mod._DNS_OVERRIDE
    assert fallback_calls == [("example.com", 80, socket.AF_INET)]

    await resolver.resolve("other.test", 80, 0)
    assert fallback_calls[-1] == ("other.test", 80, 0)

    await resolver.close()
    assert fallback_closed == [True]


# ── HTTPClient session lifecycle / send branches ──────────────────────────────


@pytest.mark.asyncio
async def test_get_session_reuses_recreates_and_override_connector(monkeypatch):
    created_sessions = []
    created_connectors = []

    class _RecordSession(_FakeSession):
        def __init__(self, **kwargs):
            super().__init__()
            self.kwargs = kwargs
            created_sessions.append(self)

    class _RecordConnector:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            created_connectors.append(self)

    monkeypatch.setattr(hc_mod.aiohttp, "ClientSession", _RecordSession)
    monkeypatch.setattr(hc_mod.aiohttp, "TCPConnector", _RecordConnector)

    class _StubAsyncResolver:
        async def resolve(self, host, port, family):
            return []

        async def close(self):
            return None

    monkeypatch.setattr(hc_mod.aiohttp, "AsyncResolver", _StubAsyncResolver)

    client = HTTPClient(verify_ssl=True)
    session = await client._get_session()
    assert created_connectors[0].kwargs == {"ssl": True}
    assert client._session_uses_override is False
    assert await client._get_session() is session

    # Closed session is replaced.
    session.closed = True
    session2 = await client._get_session()
    assert session2 is not session
    assert session.close_calls == 0  # already closed; not closed again

    # Open session whose override mode no longer matches is closed and replaced.
    session2.closed = False
    set_dns_override("example.com", "1.2.3.4")
    session3 = await client._get_session()
    assert session3 is not session2
    assert session2.close_calls == 1
    assert client._session_uses_override is True
    assert "resolver" in created_connectors[-1].kwargs
    assert isinstance(created_connectors[-1].kwargs["resolver"], hc_mod._OverrideResolver)

    # Switching back closes the override session too.
    clear_dns_override()
    session4 = await client._get_session()
    assert session4 is not session3
    assert session3.close_calls == 1
    assert client._session_uses_override is False


@pytest.mark.asyncio
async def test_send_merges_custom_headers_and_handles_bad_charset():
    custom_headers.set_headers({"X-Project": "1"})
    session = _FakeSession(resp=_FakeResp(body=b"\xc3\xa9", charset="not-a-charset"))
    client = HTTPClient(extra_headers={"X-Project": "extra", "X-Extra": "2"})
    client._session = session
    req = ParsedRequest(method="GET", url="http://x/", headers={"X-Project": "request", "Accept": "*/*"})
    resp = await client.send(req)
    headers = session.request_args[0][2]["headers"]
    assert headers["X-Project"] == "1"  # custom header wins over request and extra_headers
    assert headers["X-Extra"] == "2"
    assert resp.body == "é"  # bad charset falls back to utf-8 decode
    assert resp._raw_body == b"\xc3\xa9"


def test_http_client_enable_dns_override_and_shared_without_cfg(monkeypatch):
    client = HTTPClient()
    client.enable_dns_override(True)
    assert client._dns_override_enabled is True
    client.enable_dns_override(True)  # same value: no change needed
    assert client._dns_override_enabled is True
    client.enable_dns_override(False)
    assert client._dns_override_enabled is False

    shared = hc_mod.get_shared_http_client(follow_redirects=False, extra_headers={"A": "b"})
    assert isinstance(shared, HTTPClient)
    assert shared._verify_ssl is True
    assert shared._timeout.total == 10
    assert shared._follow_redirects is False
    assert shared._extra_headers == {"A": "b"}


# ── logging._NamedLogger ──────────────────────────────────────────────────────


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages: list[tuple[str, str]] = []

    def emit(self, record):
        self.messages.append((record.levelname, record.getMessage()))


@pytest.fixture
def clean_named_logger_filters():
    _NamedLogger.reset()
    yield
    _NamedLogger.reset()


def _capture(logger: logging.Logger) -> _ListHandler:
    handler = _ListHandler()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    return handler


def test_named_logger_configure_filters_and_parent_lookup(clean_named_logger_filters):
    logger = _NamedLogger("pkg.sub.mod")
    handler = _capture(logger)

    # Not configured -> everything passes.
    logger.debug("d0")
    logger.info("i0")
    logger.warning("w0")
    logger.error("e0")
    assert [m for _, m in handler.messages] == ["d0", "i0", "w0", "e0"]

    _NamedLogger.configure({"pkg.sub": "-debug,+warning", "pkg.off": "off", "pkg.only": ""})
    handler.messages.clear()
    logger.debug("d1")  # filtered out by parent "pkg.sub"
    logger.info("i1")  # default enabled levels include error/critical only + added warning
    logger.warning("w1")
    logger.error("e1")  # error always passes
    assert [m for _, m in handler.messages] == ["w1", "e1"]

    # Exact module match takes priority over parent.
    _NamedLogger.configure({"pkg.sub.mod": "off", "pkg": "+info"})
    handler.messages.clear()
    logger.debug("d2")
    logger.info("i2")
    logger.error("e2")
    assert [m for _, m in handler.messages] == ["e2"]

    # Parent's "+info" allows info (and error/critical) for another child.
    other = _NamedLogger("pkg.other")
    other_handler = _capture(other)
    other.info("allowed")
    other.warning("blocked")
    other.error("always")
    assert [m for _, m in other_handler.messages] == ["allowed", "always"]

    # Unmatched logger passes everything.
    free = _NamedLogger("unrelated")
    free_handler = _capture(free)
    free.debug("free-debug")
    assert free_handler.messages == [("DEBUG", "free-debug")]

    _NamedLogger.reset()
    handler.messages.clear()
    logger.debug("d3")
    assert handler.messages == [("DEBUG", "d3")]
