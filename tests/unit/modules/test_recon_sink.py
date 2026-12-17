"""P2.2: the discovery sink — one writer, a fake sink needs no SiteMap.

The runner used to duck-type the SiteMap and emit UI events itself. Now it
talks only to the `DiscoverySink` protocol: a test sink records hosts, endpoints
and reports without a database, a screen or an event bus.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.ai_discovery")

from pentool.modules.ai_discovery.runner import DiscoveryRunner
from pentool.modules.ai_discovery.sink import DiscoverySink, SiteMapSink

from pentool.utils.parser import ParsedRequest, ParsedResponse


class _FakeClient:
    def __init__(self, routes: dict) -> None:
        self.routes = routes

    async def send(self, request: ParsedRequest) -> ParsedResponse:
        status, body = self.routes.get(request.url, (404, "not found"))
        return ParsedResponse(status=status, reason="OK", headers={"Content-Type": "text/html"}, body=body)

    async def close(self) -> None:
        return None


class _FakeResolver:
    async def resolve_batch(self, hosts, concurrency: int = 10):  # noqa: ANN001, ARG002
        return {host: _Dns(None) for host in hosts}

    async def resolve(self, host: str):  # noqa: ARG002
        return _Dns(None)


class _Dns:
    def __init__(self, ip: str | None) -> None:
        self.first_ip = ip
        self.cname = None
        self.ip = ip
        self.mx_records = []
        self.txt_records = []


class _Crt:
    async def get_subdomains_detailed(self, domain: str):  # noqa: ANN001, ARG002
        return _CrtResult(set())


class _CrtResult:
    def __init__(self, subdomains: set[str]) -> None:
        self.subdomains = subdomains
        self.error = None


class FakeSink:
    """Implements only the DiscoverySink contract — no SiteMap, no event bus."""

    def __init__(self) -> None:
        self.hosts: list[str] = []
        self.endpoints: list[tuple[str, str, dict]] = []
        self.reports: list[object] = []
        self.flushes = 0
        self.known: dict[str, list[str]] = {}
        self.meta: dict[tuple[str, str], dict] = {}

    async def record_host(self, host: str, scheme: str = "https") -> None:  # noqa: ARG002
        self.hosts.append(host)

    async def record_endpoint(self, host: str, path: str, **metadata) -> None:  # noqa: ANN003
        self.endpoints.append((host, path, dict(metadata)))

    async def record_report(self, report) -> None:  # noqa: ANN001
        self.reports.append(report)

    async def flush(self, *, force: bool = False) -> None:  # noqa: ARG002
        self.flushes += 1

    def known_paths(self, host: str, scheme: str = "https") -> list[str]:  # noqa: ARG002
        return list(self.known.get(host, []))

    def metadata(self, host: str, path: str) -> dict:
        return dict(self.meta.get((host, path), {}))


def _runner(sink: FakeSink) -> DiscoveryRunner:
    routes = {
        "https://example.com/": (200, "<html>root</html>"),
        "https://example.com/admin": (200, "<html>panel</html>"),
    }
    return DiscoveryRunner(
        http_client=_FakeClient(routes),
        resolver=_FakeResolver(),
        crt_client=_Crt(),
        sink=sink,
        enable_ai=False,
        auto_scope=False,
        concurrency=2,
    )


def test_a_fake_sink_satisfies_the_protocol() -> None:
    assert isinstance(FakeSink(), DiscoverySink)


def test_the_runner_rejects_an_object_that_is_not_a_sink() -> None:
    with pytest.raises(TypeError):
        DiscoveryRunner(sink=object())  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_runner_writes_hosts_endpoints_and_report_through_the_sink() -> None:
    sink = FakeSink()
    runner = _runner(sink)

    report = await runner.run(
        "example.com",
        run_subdomains=False,
        run_endpoints=True,
        run_real_ip=False,
        run_param_fuzz=False,
    )

    assert sink.hosts == ["example.com"], f"the entered host did not reach the sink: {sink.hosts}"
    paths = [path for _host, path, _meta in sink.endpoints]
    assert "/admin" in paths, f"verified endpoint missing: {paths}"
    endpoint = next(meta for _host, path, meta in sink.endpoints if path == "/admin")
    assert endpoint["status"] == 200 and endpoint["content_type"] == "text/html"
    assert sink.reports == [report], "the report must be written by the sink"
    assert sink.flushes >= 1


@pytest.mark.asyncio
async def test_a_stopped_run_still_hands_the_partial_report_to_the_sink() -> None:
    from pentool.modules.ai_discovery.runner import RunControl

    control = RunControl()
    control.stop()
    sink = FakeSink()
    runner = DiscoveryRunner(
        http_client=_FakeClient({}),
        resolver=_FakeResolver(),
        crt_client=_Crt(),
        sink=sink,
        control=control,
        enable_ai=False,
        auto_scope=False,
    )

    with pytest.raises(Exception):
        await runner.run(
            "example.com", run_subdomains=False, run_endpoints=True, run_real_ip=False, run_param_fuzz=False
        )

    assert len(sink.reports) == 1, "a stopped run lost its partial report"
    assert sink.flushes >= 1


def test_sitemap_sink_records_and_flushes_a_project_sitemap() -> None:
    class _Sitemap:
        def __init__(self) -> None:
            self.added: list[tuple[str, str]] = []
            self.meta: list[dict] = []
            self.saved = 0

        def add_request(self, req, count: bool = True, source: str = "") -> None:  # noqa: ANN001, ARG002
            self.added.append((req.url, source))

        def record_metadata(self, host: str, path: str, **kwargs) -> None:  # noqa: ANN003, ARG002
            self.meta.append(dict(kwargs))

        async def save(self) -> None:
            self.saved += 1

    sitemap = _Sitemap()
    sink = SiteMapSink(sitemap=sitemap, emit_events=False)
    assert sink._default_report_writer(sitemap) is None, "a fake SiteMap has no project database"

    import asyncio

    async def run() -> None:
        await sink.record_host("example.com")
        await sink.record_endpoint(
            "example.com", "/admin", method="POST", status=200, size=10, content_type="text/html"
        )
        await sink.flush(force=True)

    asyncio.run(run())

    assert ("https://example.com/", "recon") in sitemap.added
    assert ("https://example.com/admin", "recon") in sitemap.added
    assert sitemap.meta[0]["status"] == 200
    assert sink.recorded_hosts == 1 and sink.recorded_endpoints == 1
    assert sitemap.saved >= 1


def test_the_sitemap_sink_reports_a_failed_flush_in_its_counters() -> None:
    class _BrokenSitemap:
        def add_request(self, req, count: bool = True, source: str = "") -> None:  # noqa: ANN001, ARG002
            return None

        async def save(self) -> None:
            raise OSError("disk full")

    sink = SiteMapSink(sitemap=_BrokenSitemap(), emit_events=False)

    import asyncio

    async def run() -> None:
        await sink.record_host("example.com")
        await sink.flush(force=True)

    asyncio.run(run())

    assert sink.flush_failures == 1
    assert sink.flushes == 0
