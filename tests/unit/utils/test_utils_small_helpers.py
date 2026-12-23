"""Unit tests: small utils helpers — CDN detector, URLs, rate limit, headers, cache, intercepted request."""

from __future__ import annotations

import asyncio
import threading
from datetime import datetime, timezone

import pytest

from pentool.utils import custom_headers, rate_limit
from pentool.utils.cdn_detector import KNOWN_CDN_PROVIDERS, CdnMatch, _header_confidence, detect_cdn
from pentool.utils.intercepted_request import InterceptedRequest
from pentool.utils.lru_cache import LRUCache
from pentool.utils.parser import ParsedResponse
from pentool.utils.urls import host_of, normalize_url

# ── cdn_detector ──────────────────────────────────────────────────────────────


def test_detect_cdn_none_and_provider_list():
    assert detect_cdn() is None
    assert detect_cdn(host="plain.example.com", headers={"server": "nginx"}) is None
    assert "Cloudflare" in KNOWN_CDN_PROVIDERS
    assert "Akamai" in KNOWN_CDN_PROVIDERS
    assert len(KNOWN_CDN_PROVIDERS) == 15


def test_detect_cdn_cname_match_beats_others():
    match = detect_cdn(host="x.cloudflare.net", cname="ADMIN.EXAMPLE.COM.CDN.CLOUDFLARE.NET.")
    assert match is not None
    assert match.provider == "Cloudflare"
    assert match.confidence == 1.0
    assert match.detected_by == "cname"
    assert "CNAME:" in match.evidence

    # CNAME suffix must match at the end of the hostname, not anywhere.
    assert detect_cdn(cname="cloudflare.net.evil.test") is None


def test_detect_cdn_header_confidence_levels():
    one = detect_cdn(headers={"Server": "Cloudflare"})
    assert one == CdnMatch("Cloudflare", 0.85, "header:server=cloudflare", "header")

    two = detect_cdn(headers={"Server": "Cloudflare", "CF-Ray": "abc"})
    assert two is not None
    assert two.provider == "Cloudflare"
    assert two.confidence == 0.95
    assert two.detected_by == "header"
    assert "cf-ray=abc" in two.evidence

    three = detect_cdn(headers={"Server": "Akamai", "X-Akamai-Request-Id": "1", "X-Akamai-Edge": "2"})
    assert three is not None
    assert three.provider == "Akamai"
    assert three.confidence == 0.98
    assert _header_confidence(3) == 0.98
    assert _header_confidence(2) == 0.95
    assert _header_confidence(1) == 0.85

    # Header value constraint: server=incapsula must contain "incapsula".
    imperva = detect_cdn(headers={"X-CDN": "Incapsula"})
    assert imperva is not None and imperva.provider == "Imperva (Incapsula)"


def test_detect_cdn_host_suffix_and_best_candidate():
    suffix = detect_cdn(host="a.b.fastly.net")
    assert suffix is not None
    assert suffix.provider == "Fastly"
    assert suffix.confidence == 0.5
    assert suffix.detected_by == "ip_range"
    assert suffix.evidence.startswith("host suffix:")

    # Best confidence wins: header match (0.85) beats host suffix (0.5).
    best = detect_cdn(host="x.cloudflare.net", headers={"Via": "cloudfront"})
    assert best is not None
    assert best.provider == "Amazon CloudFront"
    assert best.detected_by == "header"

    # Host suffix inside the label still matches.
    inner = detect_cdn(host="cdn.cloudflare.net")
    assert inner is not None and inner.provider == "Cloudflare"


# ── urls ──────────────────────────────────────────────────────────────────────


def test_normalize_url_branches():
    assert normalize_url("") == ""
    assert normalize_url("   ") == ""
    assert normalize_url("https://example.com/a") == "https://example.com/a"
    assert normalize_url("http://example.com") == "http://example.com"
    assert normalize_url("ws://example.com/socket") == "ws://example.com/socket"
    assert normalize_url("wss://example.com/socket") == "wss://example.com/socket"
    assert normalize_url("example.com/login?a=1") == "https://example.com/login?a=1"
    assert normalize_url("telemetry.lightpanda.io:443") == "https://telemetry.lightpanda.io:443/"
    assert normalize_url("example.com:8080/") == "https://example.com:8080/"
    assert normalize_url("//example.com/path") == "https://example.com/path"


def test_host_of_branches():
    assert host_of("https://EXAMPLE.com:8443/path") == "example.com"
    assert host_of("http://user:pass@host.test/") == "host.test"  # pragma: allowlist secret
    assert host_of("http://[::1]:8080/") == "::1"
    assert host_of("/relative/path") == ""
    assert host_of("http://[broken") == ""


# ── rate_limit ────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _reset_rate_limit():
    rate_limit.reset()
    yield
    rate_limit.reset()


def test_rate_limit_set_get_reset_and_invalid():
    assert rate_limit.get_rate_limit() == 0.0
    rate_limit.set_rate_limit(5)
    assert rate_limit.get_rate_limit() == 5.0
    rate_limit.set_rate_limit("bad")
    assert rate_limit.get_rate_limit() == 0.0
    rate_limit.set_rate_limit(-3)
    assert rate_limit.get_rate_limit() == 0.0
    rate_limit.set_rate_limit(2.5)
    rate_limit.reset()
    assert rate_limit.get_rate_limit() == 0.0


def test_host_from_url_branches():
    assert rate_limit.host_from_url("") == ""
    assert rate_limit.host_from_url("  ") == ""
    assert rate_limit.host_from_url("https://User@Example.COM:8443/path") == "example.com"
    assert rate_limit.host_from_url("example.com:8080/path") == "example.com"
    assert rate_limit.host_from_url("user@example.com") == "example.com"
    assert rate_limit.host_from_url("[2001:db8::1]:443") == "2001:db8::1"
    assert rate_limit.host_from_url("http://[broken") == ""


def test_wait_for_slot_disabled_empty_host_and_schedule(monkeypatch):
    async def _noop():
        rate_limit.set_rate_limit(0)
        await rate_limit.wait_for_slot("https://a.test/")  # disabled fast path

    asyncio.run(_noop())

    async def _empty_host():
        rate_limit.set_rate_limit(2)
        await rate_limit.wait_for_slot("/relative")  # no host -> returns immediately

    asyncio.run(_empty_host())

    async def _schedule():
        rate_limit.set_rate_limit(2)  # interval 0.5s
        clock = {"now": 100.0}
        sleeps = []

        async def _fake_sleep(seconds):
            sleeps.append(seconds)
            clock["now"] += seconds

        monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["now"])
        monkeypatch.setattr(rate_limit.asyncio, "sleep", _fake_sleep)

        await rate_limit.wait_for_slot("https://a.test/one")
        assert sleeps == []  # first slot is immediate
        await rate_limit.wait_for_slot("https://a.test/two")
        assert sum(sleeps) == pytest.approx(0.5)
        assert all(s <= 0.05 for s in sleeps)
        # Another host has its own schedule.
        sleeps.clear()
        await rate_limit.wait_for_slot("https://b.test/")
        assert sleeps == []

    asyncio.run(_schedule())


# ── custom_headers ────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _reset_custom_headers():
    custom_headers.set_headers(None)
    yield
    custom_headers.set_headers(None)


def test_custom_headers_clean_merge_and_lightpanda():
    custom_headers.set_headers(
        {
            " X-Test ": " value ",
            "": "skip",
            "Bad:Name": "skip",
            "Bad\nName": "skip",
            "X-Good": "ok",
            "X-BadValue": "line1\r\nline2",
        }
    )
    assert custom_headers.get_headers() == {"X-Test": " value ", "X-Good": "ok"}
    copy = custom_headers.get_headers()
    copy["X-Test"] = "mutated"
    assert custom_headers.get_headers()["X-Test"] == " value "

    merged = custom_headers.merge_headers({"X-Test": "base", "Other": "1"})
    assert merged == {"X-Test": " value ", "Other": "1", "X-Good": "ok"}
    assert custom_headers.merge_headers() == {"X-Test": " value ", "X-Good": "ok"}

    args = custom_headers.lightpanda_args({"Other": "1"})
    assert args == ["--http-header", "Other: 1", "--http-header", "X-Test:  value ", "--http-header", "X-Good: ok"]

    custom_headers.set_headers(None)
    assert custom_headers.get_headers() == {}


# ── lru_cache ─────────────────────────────────────────────────────────────────


def test_lru_cache_operations():
    cache: LRUCache[str, int] = LRUCache(max_size=2)
    assert cache.get("missing") is None
    cache.put("a", 1)
    cache.put("b", 2)
    assert len(cache) == 2
    assert "a" in cache and "z" not in cache
    assert cache.get("a") == 1  # a becomes most recently used
    cache.put("c", 3)  # evicts b
    assert cache.get("b") is None
    assert cache.get("a") == 1 and cache.get("c") == 3

    cache.put("a", 10)  # update existing keeps size and refreshes recency
    assert cache.get("a") == 10
    assert len(cache) == 2

    cache.invalidate("a")
    cache.invalidate("missing")
    assert "a" not in cache
    cache.clear()
    assert len(cache) == 0


# ── intercepted_request ───────────────────────────────────────────────────────


def _intercepted(**kwargs) -> InterceptedRequest:
    data = {
        "id": "r1",
        "method": "POST",
        "url": "https://example.com/login",
        "headers": {"Host": "example.com"},
        "body": "a=1",
        "timestamp": datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    }
    data.update(kwargs)
    return InterceptedRequest(**data)


def test_intercepted_request_state_and_conversion():
    req = _intercepted()
    assert req.was_modified is False
    assert req.get_state() == "waiting"
    assert req.get_response() is None

    resp = ParsedResponse(status=200, reason="OK", headers={"X": "1"}, body="ok")
    req.set_response(resp)
    assert req.get_response() is resp
    req.set_state("forwarded")
    assert req.get_state() == "forwarded"

    parsed = req.to_parsed_request()
    assert parsed.method == "POST"
    assert parsed.url == "https://example.com/login"
    assert parsed.headers == {"Host": "example.com"}
    assert parsed.body == "a=1"

    req._modified_raw = "GET / HTTP/1.1\r\n\r\n"
    assert req.was_modified is True

    payload = req.to_dict()
    assert payload["state"] == "forwarded"
    assert payload["was_modified"] is True
    assert payload["response"] == {
        "status": 200,
        "reason": "OK",
        "headers": {"X": "1"},
        "body": "ok",
    }

    restored = InterceptedRequest.from_dict(payload)
    assert restored.id == "r1"
    assert restored.state == "forwarded"
    assert restored.was_modified is True
    assert restored._modified_raw == ""
    assert restored.get_response() is not None
    assert restored.get_response().status == 200
    assert restored.get_response().body == "ok"
    assert restored.timestamp == req.timestamp


def test_intercepted_request_bytes_bodies_and_from_dict_defaults():
    resp = ParsedResponse(status=201, headers={}, body=b"bytes-resp")
    req = _intercepted(body=b"bytes-body", response=resp, is_https=True, is_websocket=True)
    payload = req.to_dict()
    assert payload["body"] == "bytes-body"
    assert payload["response"]["body"] == "bytes-resp"
    assert payload["is_https"] is True and payload["is_websocket"] is True

    minimal = InterceptedRequest.from_dict(
        {
            "id": "old",
            "timestamp": "not-a-timestamp",
            "body": "x",
        }
    )
    assert minimal.method == "GET"
    assert minimal.url == ""
    assert minimal.state == "forwarded"
    assert minimal.response is None
    assert minimal.was_modified is False
    assert minimal._modified_raw is None
    assert minimal.timestamp.tzinfo is not None

    # __post_init__ rebuilds a missing lock.
    object.__setattr__(minimal, "_lock", None)
    minimal.__post_init__()
    assert isinstance(minimal._lock, type(threading.Lock()))

    no_resp = _intercepted()
    assert no_resp.to_dict()["response"] is None
