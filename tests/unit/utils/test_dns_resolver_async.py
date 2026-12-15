"""The DNS resolver must not block the event loop.

`socket.getaddrinfo` is blocking: measured ~2.3 s per NXDOMAIN on a slow
resolver. The Recon DNS brute-force used to call it straight on the event loop
and froze the whole TUI for minutes ("started Recon, tried to switch tabs — the
interface hung"). These tests pin the threaded lookup and its timeout.
"""

from __future__ import annotations

import asyncio
import socket
import time

import pytest

from pentool.utils.dns_resolver import DnsResolver


def _fake_result(ip: str = "1.2.3.4", family: int = socket.AF_INET):
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 0))]


@pytest.fixture
def resolver(monkeypatch) -> DnsResolver:
    """A resolver with the aiodns tier disabled (not installed in CI)."""
    instance = DnsResolver(cache_ttl=0.0, timeout=2.0)

    async def _no_aiodns(host: str):  # noqa: ANN202
        return None

    monkeypatch.setattr(instance, "_resolve_aiodns", _no_aiodns)
    return instance


@pytest.mark.asyncio
async def test_stdlib_lookup_does_not_block_the_event_loop(monkeypatch, resolver: DnsResolver) -> None:  # noqa: ANN001
    def slow_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        time.sleep(0.3)
        return _fake_result()

    monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

    ticks = 0

    async def heartbeat() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(heartbeat())
    try:
        result = await resolver.resolve("example.com")
    finally:
        task.cancel()

    assert result.first_ip == "1.2.3.4"
    assert ticks >= 5, f"the event loop was blocked during the lookup (ticks={ticks})"


@pytest.mark.asyncio
async def test_stdlib_lookup_is_bounded_by_the_timeout(monkeypatch) -> None:  # noqa: ANN001
    instance = DnsResolver(cache_ttl=0.0, timeout=0.1)

    async def _no_aiodns(host: str):  # noqa: ANN202
        return None

    monkeypatch.setattr(instance, "_resolve_aiodns", _no_aiodns)

    def very_slow_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        time.sleep(2.0)
        return _fake_result()

    monkeypatch.setattr(socket, "getaddrinfo", very_slow_getaddrinfo)

    started = time.monotonic()
    result = await instance.resolve("slow.example.com")
    elapsed = time.monotonic() - started

    assert result.first_ip is None
    assert result.error and "timeout" in result.error
    assert elapsed < 1.0, f"the timeout did not cut the lookup short ({elapsed:.2f}s)"


@pytest.mark.asyncio
async def test_stdlib_lookup_keeps_records_and_error_on_gaierror(monkeypatch, resolver: DnsResolver) -> None:  # noqa: ANN001
    def v6_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        return _fake_result("1.2.3.4", socket.AF_INET) + _fake_result("::1", socket.AF_INET6) + _fake_result("1.2.3.4")

    monkeypatch.setattr(socket, "getaddrinfo", v6_getaddrinfo)
    result = await resolver.resolve("dual.example.com")
    assert result.a_records and result.a_records[0].value == "1.2.3.4"
    assert result.aaaa_records and result.aaaa_records[0].value == "::1"
    assert len(result.a_records) == 1, "duplicate IPs must be skipped"

    def failing_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        raise socket.gaierror(-2, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", failing_getaddrinfo)
    failed = await resolver.resolve("nope.example.com")
    assert failed.first_ip is None
    assert "Name or service not known" in (failed.error or "")


@pytest.mark.asyncio
async def test_a_batch_runs_its_lookups_concurrently(monkeypatch, resolver: DnsResolver) -> None:  # noqa: ANN001
    def slow_getaddrinfo(*args, **kwargs):  # noqa: ANN002, ANN003
        time.sleep(0.2)
        return _fake_result()

    monkeypatch.setattr(socket, "getaddrinfo", slow_getaddrinfo)

    hosts = [f"h{i}.example.com" for i in range(5)]
    started = time.monotonic()
    results = await resolver.resolve_batch(hosts, concurrency=5)
    elapsed = time.monotonic() - started

    assert set(results) == set(hosts)
    assert elapsed < 0.9, f"lookups ran one by one instead of concurrently ({elapsed:.2f}s)"
