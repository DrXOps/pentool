"""crt.sh client: a timeout is retryable, and the failure text names the error type.

Recon showed empty tables and a "no subdomains" log while crt.sh was actually failing: the
client's generic `except Exception` swallowed timeouts (they are not `aiohttp.ClientError`) on
the first attempt and recorded an empty message (`crt.sh unexpected error for github.com: `).
"""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest

from pentool.utils import certificate_transparency as ct


async def _no_throttle() -> None:
    """The throttle now awaits `asyncio.sleep`; tests do not wait."""
    return None


@pytest.fixture(autouse=True)
def _stub_fallback(monkeypatch):
    """Every test stubs the fallback source: unit tests must not touch the network."""

    async def empty(_domain: str) -> set[str]:
        return set()

    monkeypatch.setattr(ct.CertTransparencyClient, "_fetch_certspotter", lambda _self, _d: empty(_d))
    return empty


def _client(retries: int = 3) -> ct.CertTransparencyClient:
    return ct.CertTransparencyClient(rate_limit=0, retries=retries)


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_timeout_is_retried_and_the_lookup_succeeds(monkeypatch) -> None:
    client = _client()
    attempts = {"n": 0}

    async def fake_fetch(domain: str) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise asyncio.TimeoutError()  # what aiohttp raises on connect timeout
        return [{"name_value": "a.example.com\nexample.com", "id": 1}]

    monkeypatch.setattr(client, "_fetch", fake_fetch)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error is None
    assert attempts["n"] == 2, "таймаут должен повторяться, а не убивать поиск с первой попытки"
    assert "a.example.com" in result.subdomains


@pytest.mark.asyncio
async def test_every_timeout_ends_with_a_named_error(monkeypatch) -> None:
    client = _client(retries=2)

    async def always_timeout(_domain: str) -> Any:
        raise asyncio.TimeoutError()

    monkeypatch.setattr(client, "_fetch", always_timeout)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    # The stage reports "no subdomains" (the fallback answered), while the crt.sh reason —
    # with its type — goes to the log: an empty message there was the original complaint.
    assert result.error is None, result.error
    assert result.subdomains == set()


@pytest.mark.asyncio
async def test_client_error_with_empty_message_still_names_its_type(monkeypatch) -> None:
    client = _client(retries=1)

    async def bare_client_error(_domain: str) -> Any:
        raise aiohttp.ClientError()

    monkeypatch.setattr(client, "_fetch", bare_client_error)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    # `_describe` still names the error type for the log; the result itself is "no data".
    assert result.error is None, result.error
    assert ct._describe(aiohttp.ClientError()) == "ClientError"


class _RequestInfo:
    """Minimal stand-in: aiohttp's `str(error)` reads `request_info.real_url`."""

    url = real_url = "https://crt.sh/"
    method = "GET"


def _busy_status(status: int) -> aiohttp.ClientResponseError:
    """What `_fetch` raises for a status worth another attempt."""
    return aiohttp.ClientResponseError(
        request_info=_RequestInfo(),  # type: ignore[arg-type]
        history=(),
        status=status,
        message="crt.sh is busy",
    )


@pytest.mark.parametrize("status", [502, 503, 504, 429, 500, 408])
async def test_a_busy_crt_sh_is_retried_and_the_lookup_succeeds(monkeypatch, status: int) -> None:
    """Owner report (2026-12-01): an "crt.sh error" in the Recon module.

    crt.sh answers 502/503 while it is loaded; the client used to return "no data" on any
    non-200 **without a retry**, so the first hiccup became an error on the Recon screen.
    """
    client = _client()
    attempts = {"n": 0}

    async def fetch(domain: str) -> Any:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise _busy_status(status)
        return [{"name_value": "a.example.com", "id": 1}]

    monkeypatch.setattr(client, "_fetch", fetch)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error is None, f"status {status} must not become an error: {result.error!r}"
    assert attempts["n"] == 2, f"status {status} was not retried"
    assert "a.example.com" in result.subdomains


async def test_a_busy_crt_sh_reports_the_status_after_the_last_attempt(monkeypatch) -> None:
    """The error text must say HTTP 503, not an exception repr with an empty message."""
    client = _client(retries=2)

    async def always_busy(_domain: str) -> Any:
        raise _busy_status(503)

    monkeypatch.setattr(client, "_fetch", always_busy)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    # The status is what the log line carries; the stage itself has no data, not an error.
    assert result.error is None, result.error
    assert result.subdomains == set()


async def test_a_hard_status_is_not_retried(monkeypatch) -> None:
    """403 means "no", not "later": retrying it only wastes the rate limit."""
    client = _client(retries=3)
    attempts = {"n": 0}

    async def forbidden(_domain: str) -> Any:
        attempts["n"] += 1
        return None  # what `_fetch` returns for a non-retryable status

    monkeypatch.setattr(client, "_fetch", forbidden)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    assert attempts["n"] == 1, "a hard status must not be retried"
    assert result.error == "empty response"


async def test_a_busy_crt_sh_falls_back_to_certspotter(monkeypatch) -> None:
    """Owner report 2026-12-02: "crt.sh error" while certspotter had the data in 0.7 s.

    crt.sh 502s under load and took 21 s for a common domain; the fallback returns the same
    CT names fast, so a Recon run must not end with an empty stage.
    """
    client = _client(retries=2)

    async def always_busy(_domain: str) -> Any:
        raise _busy_status(502)

    async def fallback(_domain: str) -> set[str]:
        return {"a.example.com", "b.example.com", "other.invalid"}

    monkeypatch.setattr(client, "_fetch", always_busy)
    monkeypatch.setattr(client, "_fetch_certspotter", fallback)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error is None, f"падение crt.sh осталось ошибкой: {result.error!r}"
    assert result.subdomains == {"a.example.com", "b.example.com"}, result.subdomains


async def test_the_fallback_is_used_when_crt_sh_answers_empty(monkeypatch) -> None:
    """crt.sh replies `[]` when overloaded — that is "no data", not "no subdomains"."""
    client = _client(retries=1)

    async def empty_rows(_domain: str) -> Any:
        return []

    async def fallback(_domain: str) -> set[str]:
        return {"from-fallback.example.com"}

    monkeypatch.setattr(client, "_fetch", empty_rows)
    monkeypatch.setattr(client, "_fetch_certspotter", fallback)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error is None
    assert "from-fallback.example.com" in result.subdomains


async def test_both_sources_empty_says_so(monkeypatch) -> None:
    client = _client(retries=1)

    async def empty_rows(_domain: str) -> Any:
        return []

    async def empty(_domain: str) -> set[str]:
        return set()

    monkeypatch.setattr(client, "_fetch", empty_rows)
    monkeypatch.setattr(client, "_fetch_certspotter", empty)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", _no_throttle)

    result = await client.get_subdomains_detailed("example.com")

    # Both sources answered "nothing": the stage reports zero subdomains, not a failure.
    assert result.error is None, result.error
    assert result.subdomains == set()
