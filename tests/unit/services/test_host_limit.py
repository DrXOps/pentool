"""Per-host request limit: the project-wide cap on requests per second per host.

One project setting applies to every scanning module (Scanner, Intruder,
Recon, Spider). These tests cover storage, the shared limiter and the wiring
into the modules: a leaked limit or a missing wait is the failure that would
hammer a target.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from pentool.core.db_schema import init_db
from pentool.services import host_limit
from pentool.utils import rate_limit


@pytest.fixture(autouse=True)
def _clean_limit():
    rate_limit.reset()
    yield
    rate_limit.reset()


async def _new_project(tmp_path, name: str) -> str:  # noqa: ANN001
    path = str(tmp_path / f"{name}.db")
    await init_db(path)
    return path


def test_validate_rejects_zero_negative_and_non_numeric() -> None:
    assert host_limit.validate(0)
    assert host_limit.validate(-1)
    assert host_limit.validate("abc")
    assert host_limit.validate(host_limit.MAX_REQUESTS_PER_SECOND + 1)
    assert host_limit.validate(0.5) is None
    assert host_limit.validate(5) is None


@pytest.mark.asyncio
async def test_limit_is_stored_per_project_and_switches_with_the_project(tmp_path) -> None:  # noqa: ANN001
    project_a = await _new_project(tmp_path, "a")
    project_b = await _new_project(tmp_path, "b")

    await host_limit.save(project_a, host_limit.HostRateLimit(True, 2.0))
    assert rate_limit.get_rate_limit() == 2.0

    await host_limit.save(project_b, host_limit.HostRateLimit(True, 7.0))
    assert rate_limit.get_rate_limit() == 7.0

    await host_limit.load_and_apply(project_a)
    assert rate_limit.get_rate_limit() == 2.0, "returning to project A must restore A's limit"

    await host_limit.load_and_apply(project_b)
    assert rate_limit.get_rate_limit() == 7.0


@pytest.mark.asyncio
async def test_disabled_limit_clears_the_active_one(tmp_path) -> None:  # noqa: ANN001
    project = await _new_project(tmp_path, "p")
    await host_limit.save(project, host_limit.HostRateLimit(True, 4.0))
    await host_limit.save(project, host_limit.HostRateLimit(False, 4.0))
    assert rate_limit.get_rate_limit() == 0.0

    loaded = await host_limit.load_and_apply(project)
    assert loaded.enabled is False
    assert rate_limit.get_rate_limit() == 0.0


@pytest.mark.asyncio
async def test_save_rejects_an_invalid_rate(tmp_path) -> None:  # noqa: ANN001
    project = await _new_project(tmp_path, "p")
    with pytest.raises(ValueError):
        await host_limit.save(project, host_limit.HostRateLimit(True, 0))


def test_host_from_url_handles_urls_hosts_ports_and_ipv6() -> None:
    assert rate_limit.host_from_url("https://example.com/path?x=1") == "example.com"
    assert rate_limit.host_from_url("http://Example.COM:8080/") == "example.com"
    assert rate_limit.host_from_url("example.com") == "example.com"
    assert rate_limit.host_from_url("example.com:443") == "example.com"
    assert rate_limit.host_from_url("user@example.com/path") == "example.com"
    assert rate_limit.host_from_url("http://[::1]:8080/") == "::1"
    assert rate_limit.host_from_url("") == ""


@pytest.mark.asyncio
async def test_no_limit_means_no_wait() -> None:
    rate_limit.set_rate_limit(0)
    started = time.monotonic()
    for _ in range(20):
        await rate_limit.wait_for_slot("https://example.com/")
    assert time.monotonic() - started < 0.2


@pytest.mark.asyncio
async def test_limit_spaces_requests_to_the_same_host() -> None:
    rate_limit.set_rate_limit(10.0)  # 100 ms between requests
    stamps: list[float] = []
    for _ in range(4):
        await rate_limit.wait_for_slot("https://example.com/a")
        stamps.append(time.monotonic())
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert all(gap >= 0.08 for gap in gaps), f"requests closer than the limit: {gaps}"


@pytest.mark.asyncio
async def test_limit_is_per_host_not_global() -> None:
    rate_limit.set_rate_limit(1.0)  # one request per second
    # Reserve a slot on host A, host B must still be free immediately.
    await rate_limit.wait_for_slot("https://a.example.com/")
    started = time.monotonic()
    await rate_limit.wait_for_slot("https://b.example.com/")
    assert time.monotonic() - started < 0.2, "a busy host blocked another host"


@pytest.mark.asyncio
async def test_a_new_limit_does_not_inherit_the_old_schedule() -> None:
    rate_limit.set_rate_limit(0.1)  # one request per 10 seconds
    await rate_limit.wait_for_slot("https://example.com/")
    rate_limit.set_rate_limit(50.0)  # operator raises the limit
    started = time.monotonic()
    await rate_limit.wait_for_slot("https://example.com/")
    assert time.monotonic() - started < 0.2


@pytest.mark.asyncio
async def test_wait_is_cancellable_at_a_very_low_limit() -> None:
    """A cancelled worker (Stop) must not stay stuck in the wait."""
    rate_limit.set_rate_limit(0.01)  # one request per 100 seconds
    await rate_limit.wait_for_slot("https://example.com/")  # slot 1: immediate
    task = asyncio.create_task(rate_limit.wait_for_slot("https://example.com/"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_the_log_line_names_the_active_limit() -> None:
    """The Scanner and Recon logs must say whether a per-host limit is in force."""
    rate_limit.set_rate_limit(0)
    assert "unlimited" in host_limit.active_limit_text()

    rate_limit.set_rate_limit(2.5)
    text = host_limit.active_limit_text()
    assert "2.5 req/s" in text, text
    assert "Settings" in text, "the line must point at where the limit is configured"
