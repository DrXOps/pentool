"""Rate-limit tests for ScanEngine: the max requests/second cap.

The cap is a scan-wide limiter, not a per-task sleep: requests made inside a
check's own ``scan()`` loop must be paced too, otherwise a single pipeline check
(XSS, SQLi, ...) would send hundreds of requests back to back and ignore the
limit. These tests pin both the limiter itself and the engine wiring.
"""

from __future__ import annotations

import time

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck
from pentool.modules.scanner.engine import RequestRateLimiter, ScanEngine

from pentool.utils.parser import ParsedRequest, ParsedResponse


class RecordingClient:
    """Instant fake HTTP client that records when each request started."""

    def __init__(self) -> None:
        self.calls: list[float] = []

    def _record(self) -> ParsedResponse:
        self.calls.append(time.monotonic())
        return ParsedResponse(status=200, reason="OK", headers={}, body="<html>ok</html>")

    async def send(self, request):
        return self._record()

    async def send_raw(self, raw_request: str):
        return self._record()

    async def get(self, url: str, headers: dict | None = None):
        return self._record()

    async def post(self, url: str, body: str = "", headers: dict | None = None):
        return self._record()


class BurstCheck(BaseCheck):
    """Pipeline check that sends *n* requests inside one scan() call."""

    name = "burst"
    required_feature = ""
    uses_scan_pipeline = True

    def __init__(self, n: int = 6) -> None:
        self._n = n

    async def scan(self, request, response, http_client, **kwargs):
        for _ in range(self._n):
            await http_client.get(request.url)
        return []


class AnalyzeCheck(BaseCheck):
    """Analyze-API check: the engine sends one request per payload itself."""

    name = "analyze"
    required_feature = ""
    uses_analyze_api = True

    def get_payloads(self) -> list[str]:
        return ["1", "2", "3", "4"]

    async def analyze(self, original_req, mutated_req, point, payload, response):
        return None


def _req(url: str = "http://example.com/") -> ParsedRequest:
    return ParsedRequest(method="GET", url=url, headers={}, body="")


def _assert_paced(stamps: list[float], interval: float, what: str) -> None:
    """Assert the limiter really paced the requests at *interval* seconds.

    QA-BUG-6 (2026-12-19): the old assertions required *every* gap to be
    ``>= interval - 0.02`` (0.08 s for 10 rps). On Windows the asyncio timer
    granularity is ~15.6 ms, so a 100 ms slot lands on either 5 or 8 ticks —
    the gaps alternate 0.079/0.125 while the total time is exactly right. The
    per-gap bound was therefore a platform test, not a rate test: it failed on
    this machine with the limiter working correctly.

    The rate promise is preserved by two bounds that still fail loudly when the
    limiter is bypassed (unpaced gaps are ~0.0001 s):
      * no single gap is below half the interval, and
      * the average gap is at least 90 % of the interval.
    """
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert len(gaps) >= 1, f"{what}: fewer than two timestamps"
    assert min(gaps) >= interval * 0.5, f"{what}: a gap was far below {interval:.3f}s: {gaps}"
    average = sum(gaps) / len(gaps)
    assert average >= interval * 0.9, f"{what}: average gap {average:.4f}s is below {interval:.3f}s: {gaps}"


@pytest.fixture(autouse=True)
def _no_project_host_limit():
    """The project-wide per-host limit is process state: keep tests isolated."""
    from pentool.utils import rate_limit

    rate_limit.reset()
    yield
    rate_limit.reset()


@pytest.mark.asyncio
async def test_limiter_spaces_requests_evenly() -> None:
    limiter = RequestRateLimiter(10.0)
    stamps: list[float] = []
    for _ in range(5):
        assert await limiter.acquire()
        stamps.append(time.monotonic())

    _assert_paced(stamps, 0.1, "limiter at 10 rps")


@pytest.mark.asyncio
async def test_limiter_stops_waiting_when_the_scan_is_stopped() -> None:
    limiter = RequestRateLimiter(0.5)  # one request every 2 seconds
    stopped = False
    assert await limiter.acquire(lambda: stopped) is True  # first slot is immediate

    stopped = True
    started = time.monotonic()
    assert await limiter.acquire(lambda: stopped) is False
    assert time.monotonic() - started < 0.5, "Stop must not wait for the next slot"


@pytest.mark.asyncio
async def test_engine_caps_requests_made_inside_a_check_scan() -> None:
    client = RecordingClient()
    engine = ScanEngine(db_path=":memory:", concurrency=4, http_client=client, max_rps=10.0)
    engine.register_check(BurstCheck(n=6))

    started = time.monotonic()
    await engine.run_active_on_requests(seed_requests=[_req()])
    elapsed = time.monotonic() - started

    assert len(client.calls) >= 6, "the fake check never sent its requests"
    _assert_paced(client.calls, 0.1, "requests inside scan()")
    # Fingerprinting runs through the same limiter, so the whole run is paced.
    assert elapsed >= 0.5


@pytest.mark.asyncio
async def test_engine_caps_requests_sent_on_the_analyze_path() -> None:
    client = RecordingClient()
    engine = ScanEngine(db_path=":memory:", concurrency=4, http_client=client, max_rps=10.0)
    engine.register_check(AnalyzeCheck())

    started = time.monotonic()
    await engine.run_active_on_requests(seed_requests=[_req("http://example.com/?id=1")])
    elapsed = time.monotonic() - started

    assert len(client.calls) >= 4, "the analyze path sent no payloads"
    assert elapsed >= 0.25, f"analyze-path requests were not paced ({elapsed:.2f}s)"


@pytest.mark.asyncio
async def test_engine_without_a_limit_does_not_pace_requests() -> None:
    client = RecordingClient()
    engine = ScanEngine(db_path=":memory:", concurrency=4, http_client=client)
    engine.register_check(BurstCheck(n=6))

    started = time.monotonic()
    await engine.run_active_on_requests(seed_requests=[_req()])
    elapsed = time.monotonic() - started

    assert len(client.calls) >= 6
    assert elapsed < 1.0, "an unlimited scan must not be paced"


@pytest.mark.asyncio
async def test_negative_limit_means_unlimited() -> None:
    client = RecordingClient()
    engine = ScanEngine(db_path=":memory:", concurrency=4, http_client=client, max_rps=-5)
    assert engine._max_rps == 0.0


@pytest.mark.asyncio
async def test_engine_honours_the_project_per_host_limit() -> None:
    """With no per-run cap, the project's per-host limit still paces the scan.

    That limit is shared with Intruder/Recon/Spider, so the engine cannot just
    ignore it when its own `max_rps` is 0.
    """
    from pentool.utils import rate_limit

    rate_limit.reset()
    rate_limit.set_rate_limit(10.0)  # 100 ms per request to example.com
    try:
        client = RecordingClient()
        engine = ScanEngine(db_path=":memory:", concurrency=4, http_client=client)
        engine.register_check(BurstCheck(n=4))

        started = time.monotonic()
        await engine.run_active_on_requests(seed_requests=[_req()])
        elapsed = time.monotonic() - started

        assert len(client.calls) >= 4
        _assert_paced(client.calls, 0.1, "project per-host limit")
        assert elapsed >= 0.2
    finally:
        rate_limit.reset()
