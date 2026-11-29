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
    monkeypatch.setattr(client, "_throttle", lambda: None)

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
    monkeypatch.setattr(client, "_throttle", lambda: None)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error and "TimeoutError" in result.error, f"ошибка без типа не диагностируется: {result.error!r}"


@pytest.mark.asyncio
async def test_client_error_with_empty_message_still_names_its_type(monkeypatch) -> None:
    client = _client(retries=1)

    async def bare_client_error(_domain: str) -> Any:
        raise aiohttp.ClientError()

    monkeypatch.setattr(client, "_fetch", bare_client_error)
    monkeypatch.setattr(ct.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr(client, "_throttle", lambda: None)

    result = await client.get_subdomains_detailed("example.com")

    assert result.error == "ClientError", "пустое сообщение не должно давать пустую причину"
