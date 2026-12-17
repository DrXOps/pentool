"""DiscoveryRunner: real endpoint reconnaissance (not a fixed path list).

Covers the reworked pipeline with a fake HTTP client and resolver:

* endpoints come from the wordlist, robots.txt, sitemap.xml and HTML links;
* soft-404 pages do not count as endpoints;
* every request is counted;
* Stop unwinds a run immediately and Pause blocks it (the same run continues);
* the site map receives the endpoint with ``source="recon"``.
"""

from __future__ import annotations

import pytest

pytest.importorskip("pentool.modules.ai_discovery")

from pentool.modules.ai_discovery.runner import (
    DiscoveryRunner,
    DiscoveryStoppedError,
    RunControl,
)

from pentool.utils.parser import ParsedRequest, ParsedResponse


class FakeClient:
    """Route-table HTTP client: url -> (status, body) or a callable."""

    def __init__(self, routes: dict, default=(404, "not found")) -> None:
        self.routes = routes
        self.default = default
        self.requests: list[ParsedRequest] = []

    def _answer(self, url: str):
        route = self.routes.get(url)
        if route is None:
            route = self.routes.get(url.split("?")[0])
        if callable(route):
            route = route(url)
        if route is None:
            return self.default
        return route

    async def send(self, request: ParsedRequest) -> ParsedResponse:
        self.requests.append(request)
        status, body = self._answer(request.url)
        return ParsedResponse(
            status=status,
            reason="OK" if status < 400 else "Error",
            headers={"Content-Type": "text/html"},
            body=body,
        )

    async def close(self) -> None:
        return None


class FakeResolver:
    def __init__(self, hosts: dict[str, str]) -> None:
        self._hosts = hosts

    async def resolve_batch(self, hosts, concurrency: int = 10):  # noqa: ANN001, ARG002
        out = {}
        for host in hosts:
            ip = self._hosts.get(host)
            out[host] = _Dns(ip)
        return out

    async def resolve(self, host: str):
        return _Dns(self._hosts.get(host))


class _CrtResult:
    def __init__(self, subdomains) -> None:  # noqa: ANN001
        self.subdomains = set(subdomains or ())
        self.error = None


class FakeCrtClient:
    """Certificate-transparency stub: tests must not reach the network."""

    def __init__(self, subdomains=()) -> None:  # noqa: ANN001
        self._subdomains = subdomains
        self.calls = 0

    async def get_subdomains_detailed(self, domain: str) -> _CrtResult:  # noqa: ARG002
        self.calls += 1
        return _CrtResult(self._subdomains)


class _Dns:
    def __init__(self, ip: str | None) -> None:
        self.first_ip = ip
        self.cname = None
        self.ip = ip
        self.mx_records = []
        self.txt_records = []


class _Sitemap:
    def __init__(self) -> None:
        self.added: list[tuple[str, str]] = []
        self.saved = 0

    def add_request(self, req, count: bool = True, source: str = "") -> None:  # noqa: ANN001, ARG002
        self.added.append((req.url, source))

    async def save(self) -> None:
        self.saved += 1


BASE = "https://example.com"


def _routes() -> dict:
    return {
        f"{BASE}/": (200, "<html><a href='/discovered/page'>p</a><script src='/app.js'></script></html>"),
        f"{BASE}/app.js": (200, "const x = '/api/hidden';"),
        f"{BASE}/robots.txt": (200, "User-agent: *\nDisallow: /robots-only\n"),
        f"{BASE}/sitemap.xml": (200, "<urlset><url><loc>https://example.com/from-sitemap</loc></url></urlset>"),
        f"{BASE}/admin": (200, "<html>panel</html>"),
        f"{BASE}/discovered/page": (200, "<html>ok</html>"),
        f"{BASE}/robots-only": (200, "<html>secret</html>"),
        f"{BASE}/from-sitemap": (200, "<html>page</html>"),
        f"{BASE}/api/hidden": (200, '{"ok": true}'),
        # anything else (incl. the random soft-404 probe) is 404 from `default`
    }


@pytest.mark.asyncio
async def test_endpoints_come_from_wordlist_robots_sitemap_and_page_links() -> None:
    client = FakeClient(_routes())
    runner = DiscoveryRunner(
        http_client=client, resolver=FakeResolver({"example.com": "1.2.3.4"}), crt_client=FakeCrtClient()
    )

    report = await runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False)

    paths = {ep.path for ep in report.endpoints}
    assert "/admin" in paths, "wordlist path not verified"
    assert "/robots-only" in paths, "robots.txt path not harvested"
    assert "/from-sitemap" in paths, "sitemap path not harvested"
    assert "/discovered/page" in paths, "HTML link not harvested"
    assert "/api/hidden" in paths, "JS path not harvested"
    assert len(client.requests) > 30, "only a handful of requests - recon is not real"


@pytest.mark.asyncio
async def test_soft_404_response_is_not_an_endpoint() -> None:
    """A server that answers every path with the same page must not
    produce a hundred "alive" endpoints."""
    body = "<html>same page for everything</html>"
    client = FakeClient(_routes(), default=(200, body))
    runner = DiscoveryRunner(http_client=client, resolver=FakeResolver({}), crt_client=FakeCrtClient())

    report = await runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False)

    assert report.endpoints == [], f"soft-404 treated as endpoints: {[e.path for e in report.endpoints][:5]}"


@pytest.mark.asyncio
async def test_every_request_is_counted() -> None:
    client = FakeClient(_routes())
    runner = DiscoveryRunner(http_client=client, resolver=FakeResolver({}), crt_client=FakeCrtClient())

    await runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False)

    assert runner.request_count == len(client.requests)
    assert runner.request_count > 0


@pytest.mark.asyncio
async def test_sitemap_is_filled_and_saved() -> None:
    sitemap = _Sitemap()
    client = FakeClient(_routes())
    runner = DiscoveryRunner(
        http_client=client,
        resolver=FakeResolver({}),
        sitemap=sitemap,
        crt_client=FakeCrtClient(),
    )

    await runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False)

    urls = dict(sitemap.added)
    assert any(url.endswith("/admin") for url in urls), "endpoint not written to the site map"
    assert all(source == "recon" for source in urls.values())
    assert sitemap.saved >= 1


@pytest.mark.asyncio
async def test_the_entered_host_lands_in_the_sitemap_even_without_findings() -> None:
    """The domain the user typed is a host in its own right.

    Target used to receive only verified endpoints, so a run that found none left
    the site map empty — "the initial host is not added to Target".
    """
    sitemap = _Sitemap()
    runner = DiscoveryRunner(
        http_client=FakeClient({}),
        resolver=FakeResolver({}),
        sitemap=sitemap,
        crt_client=FakeCrtClient(),
    )

    await runner.run(
        "example.com",
        run_subdomains=False,
        run_endpoints=False,
        run_real_ip=False,
        run_param_fuzz=False,
    )

    urls = dict(sitemap.added)
    assert "https://example.com/" in urls, f"initial host missing from the site map: {urls}"
    assert urls["https://example.com/"] == "recon"
    assert sitemap.saved >= 1, "the host was not flushed to storage"


@pytest.mark.asyncio
async def test_alive_subdomains_land_in_the_sitemap_as_hosts() -> None:
    sitemap = _Sitemap()
    hosts = {"www.example.com": "1.2.3.4"}
    runner = DiscoveryRunner(
        http_client=FakeClient({}),
        resolver=FakeResolver(hosts),
        sitemap=sitemap,
        crt_client=FakeCrtClient(),
    )

    await runner.run(
        "example.com",
        run_subdomains=True,
        run_endpoints=False,
        run_real_ip=False,
        run_param_fuzz=False,
    )

    urls = dict(sitemap.added)
    assert "https://example.com/" in urls, f"entered host missing: {urls}"
    assert "https://www.example.com/" in urls, f"alive subdomain missing: {urls}"
    assert urls["https://www.example.com/"] == "recon"
    assert "https://mail.example.com/" not in urls, "an unresolvable wordlist name made it into the map"


@pytest.mark.asyncio
async def test_host_findings_are_emitted_for_the_target_tree() -> None:
    """`ReconDiscovered` reaches the app (EventBus has `emit`, not `publish`)."""
    from pentool.core.event_bus import EventBus, override_event_bus
    from pentool.core.events import ReconDiscovered

    bus = EventBus()
    seen: list[ReconDiscovered] = []
    bus.subscribe(ReconDiscovered, seen.append)
    hosts = {"www.example.com": "1.2.3.4"}
    with override_event_bus(bus):
        runner = DiscoveryRunner(
            http_client=FakeClient({}),
            resolver=FakeResolver(hosts),
            sitemap=_Sitemap(),
            crt_client=FakeCrtClient(),
        )
        await runner.run(
            "example.com",
            run_subdomains=True,
            run_endpoints=False,
            run_real_ip=False,
            run_param_fuzz=False,
        )

    emitted = {(event.host, event.path) for event in seen}
    assert ("example.com", "/") in emitted, f"initial host not announced: {emitted}"
    assert ("www.example.com", "/") in emitted, f"alive subdomain not announced: {emitted}"


@pytest.mark.asyncio
async def test_stop_unwinds_a_run_immediately() -> None:
    control = RunControl()
    client = FakeClient(_routes())
    runner = DiscoveryRunner(http_client=client, resolver=FakeResolver({}), control=control)
    control.stop()

    with pytest.raises(DiscoveryStoppedError):
        await runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False)

    assert client.requests == [], "a stopped run still sent requests"


@pytest.mark.asyncio
async def test_pause_blocks_requests_and_resume_continues_the_same_run() -> None:
    import asyncio

    control = RunControl()
    client = FakeClient(_routes())
    runner = DiscoveryRunner(http_client=client, resolver=FakeResolver({}), control=control)

    task = asyncio.create_task(runner.run("example.com", run_subdomains=False, run_real_ip=False, run_param_fuzz=False))
    # Let it get going, then pause.
    for _ in range(200):
        await asyncio.sleep(0.001)
        if client.requests:
            break
    control.pause()
    for _ in range(20):
        await asyncio.sleep(0.001)
    sent_while_paused = len(client.requests)
    for _ in range(30):
        await asyncio.sleep(0.001)
    assert len(client.requests) == sent_while_paused, "requests kept flowing while paused"

    control.resume()
    report = await asyncio.wait_for(task, timeout=20)
    assert client.requests, "resume did not continue the run"
    assert isinstance(report.endpoints, list)


@pytest.mark.asyncio
async def test_subdomain_wordlist_spelling_bruteforce() -> None:
    """Subdomains are enumerated, not just read from crt.sh."""
    client = FakeClient({"https://www.example.com/": (200, "ok")})
    hosts = {"www.example.com": "1.2.3.4"}
    runner = DiscoveryRunner(http_client=client, resolver=FakeResolver(hosts), crt_client=FakeCrtClient())

    report = await runner.run("example.com", run_endpoints=False, run_real_ip=False, run_param_fuzz=False)

    found = {sd.host: sd for sd in report.subdomains}
    assert "www.example.com" in found
    assert found["www.example.com"].alive is True
    assert found["www.example.com"].found_by == "dns"
    assert len(report.subdomains) > 100, "the DNS brute-force list is missing"


class _SlowOnMissClient(FakeClient):
    """Alive paths answer immediately, all the others take a moment."""

    async def send(self, request: ParsedRequest) -> ParsedResponse:
        import asyncio

        status, body = self._answer(request.url)
        if status >= 400:
            await asyncio.sleep(0.01)
        self.requests.append(request)
        return ParsedResponse(
            status=status,
            reason="OK" if status < 400 else "Error",
            headers={"Content-Type": "text/html"},
            body=body,
        )


@pytest.mark.asyncio
async def test_endpoints_are_recorded_while_the_stage_is_still_checking(tmp_path) -> None:  # noqa: ANN001
    """Findings reach the report (and the SiteMap) as they are verified.

    Owner report (2026-12-17): the tables and Target stayed empty for the whole
    wordlist stage and then jumped at once. The old code added endpoints to the
    report only after `_verify_candidates` had checked every candidate.
    """
    (tmp_path / "paths_common.txt").write_text("alive\nslow1\nslow2\nslow3\n", encoding="utf-8")
    client = _SlowOnMissClient({"https://example.com/alive": (200, "<html>ok</html>")})
    runner = DiscoveryRunner(
        http_client=client,
        resolver=FakeResolver({}),
        crt_client=FakeCrtClient(),
        data_dir=tmp_path,
        concurrency=2,
    )
    live_ticks: list[tuple[str, int]] = []

    async def on_progress(msg, done, total, extra=None):  # noqa: ANN001, ANN202
        detail = str((extra or {}).get("detail") or "")
        if (extra or {}).get("stage") == "endpoints" and "checked" in detail:
            report = runner.last_report
            live_ticks.append((detail, len(getattr(report, "endpoints", []) or [])))

    await runner.run(
        "example.com",
        run_subdomains=False,
        run_endpoints=True,
        run_real_ip=False,
        run_param_fuzz=False,
        on_progress=on_progress,
    )

    assert live_ticks, "no verification progress ticks"
    mid_stage = [(detail, count) for detail, count in live_ticks if detail.startswith("1/")]
    assert mid_stage, f"no tick after the first candidate: {live_ticks}"
    assert mid_stage[0][1] >= 1, (
        "the endpoint was verified but the report was still empty at the next tick — "
        f"findings are not published live: {live_ticks}"
    )


@pytest.mark.asyncio
async def test_stop_mid_stage_still_saves_the_endpoints_already_found(tmp_path) -> None:  # noqa: ANN001
    """Stop during verification must flush the SiteMap: found nodes used to stay in memory."""
    (tmp_path / "paths_common.txt").write_text("alive\nslow1\nslow2\n", encoding="utf-8")
    sitemap = _Sitemap()
    control = RunControl()

    class _StopAfterAlive(FakeClient):
        async def send(self, request: ParsedRequest) -> ParsedResponse:
            response = await super().send(request)
            if request.url.endswith("/alive"):
                control.stop()
            return response

    runner = DiscoveryRunner(
        http_client=_StopAfterAlive({"https://example.com/alive": (200, "<html>ok</html>")}),
        resolver=FakeResolver({}),
        crt_client=FakeCrtClient(),
        sitemap=sitemap,
        control=control,
        data_dir=tmp_path,
        concurrency=1,
    )

    with pytest.raises(DiscoveryStoppedError):
        await runner.run(
            "example.com",
            run_subdomains=False,
            run_endpoints=True,
            run_real_ip=False,
            run_param_fuzz=False,
        )

    urls = dict(sitemap.added)
    assert any(url.endswith("/alive") for url in urls), f"the verified endpoint never reached the map: {urls}"
    assert sitemap.saved >= 1, "the SiteMap was not flushed on Stop — found endpoints stayed in memory"
