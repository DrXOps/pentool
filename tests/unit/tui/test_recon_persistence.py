"""Recon results survive a restart: the report is stored in the project DB.

Before the `recon_reports` table the Recon tables lived only in the process
(`_RECON_SNAPSHOTS`): a module switch repainted them, but restarting Pentool or
opening the project in another session left Subdomains / Endpoints / Real IP /
Param Fuzz empty, even though Target's SiteMap kept the hosts and paths.
"""

from __future__ import annotations

import types
from pathlib import Path

import pytest

PRO = Path(__file__).resolve().parents[3] / "pro" / "pentool" / "modules" / "ai_discovery" / "store.py"

pytestmark = pytest.mark.skipif(not PRO.is_file(), reason="PRO tree not checked out")

if PRO.is_file():
    from pentool.modules.ai_discovery.runner import (
        DiscoveryReport,
        EndpointResult,
        ParamFuzzResult,
        RealIPResult,
        SubdomainResult,
    )
    from pentool.modules.ai_discovery.store import ReconReportStore
    from pentool.tui.screens.recon.screen import ReconScreen


def _report(domain: str = "example.com") -> DiscoveryReport:
    report = DiscoveryReport(domain=domain, errors=["crt.sh: HTTP 503"])
    report.subdomains.append(
        SubdomainResult(
            host="api.example.com",
            ip="1.2.3.4",
            cname="api.cdn.example",
            cdn="Cloudflare",
            alive=True,
            found_by="crt.sh",
        )
    )
    report.endpoints.append(
        EndpointResult(
            path="/admin",
            method="POST",
            status=200,
            content_length=1234,
            content_type="text/html",
            is_alive=True,
            host="api.example.com",
        )
    )
    report.real_ips.append(
        RealIPResult(
            domain="api.example.com",
            cdn="Cloudflare",
            real_ip="5.6.7.8",
            evidence="cname",
            alt_hosts=["direct.example.com"],
        )
    )
    report.param_fuzz.append(
        ParamFuzzResult(
            endpoint="https://api.example.com/admin",
            param="id",
            value="1'",
            baseline_status=200,
            baseline_size=1234,
            fuzzed_status=500,
            fuzzed_size=4321,
            fuzzed_time=1.5,
            interesting=True,
        )
    )
    return report


@pytest.mark.asyncio
async def test_the_report_round_trips_through_the_project_database(tmp_path) -> None:  # noqa: ANN001
    db_path = str(tmp_path / "project.db")
    store = ReconReportStore(db_path=db_path)
    try:
        assert await store.save_report(_report()) is True
    finally:
        await store.close()

    opened = ReconReportStore(db_path=db_path)
    try:
        loaded = await opened.load_latest()
    finally:
        await opened.close()

    assert loaded is not None
    assert loaded.domain == "example.com"
    assert loaded.errors == ["crt.sh: HTTP 503"]
    assert [(sd.host, sd.ip, sd.cdn, sd.alive, sd.found_by) for sd in loaded.subdomains] == [
        ("api.example.com", "1.2.3.4", "Cloudflare", True, "crt.sh")
    ]
    assert [(ep.host, ep.path, ep.method, ep.status, ep.content_length) for ep in loaded.endpoints] == [
        ("api.example.com", "/admin", "POST", 200, 1234)
    ]
    assert [(rip.domain, rip.real_ip, rip.alt_hosts) for rip in loaded.real_ips] == [
        ("api.example.com", "5.6.7.8", ["direct.example.com"])
    ]
    assert [(fr.param, fr.fuzzed_status, fr.interesting) for fr in loaded.param_fuzz] == [("id", 500, True)]


@pytest.mark.asyncio
async def test_saving_the_same_domain_twice_keeps_the_latest_report(tmp_path) -> None:  # noqa: ANN001
    db_path = str(tmp_path / "project.db")
    store = ReconReportStore(db_path=db_path)
    try:
        await store.save_report(_report("first.example"))
        newer = _report("first.example")
        newer.subdomains.clear()
        await store.save_report(newer)
        loaded = await store.load_latest()
    finally:
        await store.close()

    assert loaded is not None
    assert loaded.subdomains == [], "the newer run must win over the older one"
    assert len(loaded.endpoints) == 1


@pytest.mark.asyncio
async def test_the_screen_persists_a_report_into_the_project_db(tmp_path) -> None:  # noqa: ANN001
    db_path = str(tmp_path / "project.db")
    screen = object.__new__(ReconScreen)
    screen._store = None
    screen._store_db = ""
    screen._recon_active = False
    screen._discovery_report = None
    screen._current_domain = "example.com"

    await screen._persist_report(_report(), db_path)

    store = ReconReportStore(db_path=db_path)
    try:
        loaded = await store.load_latest()
    finally:
        await store.close()
    assert loaded is not None
    assert loaded.domain == "example.com"
    assert loaded.endpoints[0].path == "/admin"


@pytest.mark.asyncio
async def test_the_screen_restores_the_report_after_a_restart(tmp_path) -> None:  # noqa: ANN001
    db_path = str(tmp_path / "project.db")
    store = ReconReportStore(db_path=db_path)
    await store.save_report(_report())
    await store.close()

    screen = object.__new__(ReconScreen)
    screen._store = None
    screen._store_db = ""
    screen._recon_active = False
    screen._discovery_report = None
    screen._current_domain = ""
    screen._restoring = False
    painted: list[DiscoveryReport] = []
    screen._display_results = lambda report, force=False: painted.append(report)  # type: ignore[method-assign]
    screen._recon_log = lambda *_a, **_k: None  # type: ignore[method-assign]
    screen._update_dns_bypass_indicator = lambda: None  # type: ignore[method-assign]

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(type(screen), "is_mounted", property(lambda _self: True), raising=False)
    monkeypatch.setattr(
        type(screen),
        "app",
        property(lambda _self: types.SimpleNamespace(db_path=db_path)),
        raising=False,
    )
    try:
        await screen._restore_from_db_async()
    finally:
        monkeypatch.undo()

    assert painted, "the stored report was not painted on the screen"
    assert painted[0].domain == "example.com"
    assert screen._current_domain == "example.com"
    assert screen._discovery_report is not None
    assert len(screen._discovery_report.subdomains) == 1
    assert len(screen._discovery_report.endpoints) == 1


@pytest.mark.asyncio
async def test_a_project_reload_reads_that_projects_report(tmp_path) -> None:  # noqa: ANN001
    db_path = str(tmp_path / "project.db")
    store = ReconReportStore(db_path=db_path)
    await store.save_report(_report())
    await store.close()

    screen = object.__new__(ReconScreen)
    screen._recon_active = False
    screen._recon_paused = False
    screen._req_timer = None
    screen._persist_timer = None
    screen._pending_persist = None
    screen._recon_worker = None
    screen._control = None
    screen._runner = None
    screen._discovery_report = None
    screen._current_domain = ""
    screen._run_phases = None
    screen._paint_sig = {}
    screen._subdomain_rows = []
    screen._endpoint_rows = []
    screen._real_ip_results = []
    screen._fuzz_results = []
    screen._store = None
    screen._store_db = ""
    screen._restoring = False
    painted: list[DiscoveryReport] = []
    screen._display_results = lambda report, force=False: painted.append(report)  # type: ignore[method-assign]
    screen._update_dns_bypass_indicator = lambda: None  # type: ignore[method-assign]
    screen._set_running_state = lambda *_a, **_k: None  # type: ignore[method-assign]
    screen._refresh_stats = lambda: None  # type: ignore[method-assign]
    screen._clear_view = lambda: None  # type: ignore[method-assign]
    screen._restore_snapshot_async = lambda: None  # type: ignore[method-assign]

    def _reset() -> None:
        screen._discovery_report = None
        screen._current_domain = ""
        screen._paint_sig = {}
        screen._subdomain_rows = []
        screen._endpoint_rows = []
        screen._real_ip_results = []
        screen._fuzz_results = []
        screen._recon_active = False

    screen._reset_project_state = _reset  # type: ignore[method-assign]

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(type(screen), "is_mounted", property(lambda _self: True), raising=False)
    monkeypatch.setattr(
        type(screen),
        "app",
        property(lambda _self: types.SimpleNamespace(db_path=db_path)),
        raising=False,
    )
    try:
        await screen.reload_from_project(db_path)
    finally:
        monkeypatch.undo()

    assert painted, "the report of the opened project was not restored"
    assert painted[0].domain == "example.com"
    assert screen._current_domain == "example.com"
