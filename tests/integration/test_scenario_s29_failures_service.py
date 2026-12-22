"""S29 failure scenario at service level — 500, timeout, Scanner 403, Intruder stop.

Everything goes over real localhost sockets (real stub HTTP servers, no
aioresponses mocks — aiohttp 3.14.3 + aioresponses 0.7.9 is broken in this env).
Offline and deterministic; marker ``integration``; budget < 90 s.
"""

from __future__ import annotations

import asyncio
import http.server
import logging
import socket
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from pentool.core.event_bus import EventBus
from pentool.core.events import IntruderFinished, IntruderResultAdded, ScanFinished
from pentool.utils.parser import ParsedRequest

pytestmark = pytest.mark.integration


# ── Local stub servers ─────────────────────────────────────────────────────────


class _StubHandler(http.server.BaseHTTPRequestHandler):
    status = 200
    body = b"ok"

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        data = self.body
        self.send_response(self.status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        return None


def _handler_for(status: int, body: bytes) -> type[_StubHandler]:
    return type("_Stub", (_StubHandler,), {"status": status, "body": body})


@contextmanager
def _http_stub(status: int, body: bytes):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(status, body))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _LogCapture(logging.Handler):
    def __init__(self, prefix: str) -> None:
        super().__init__()
        self.prefix = prefix
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(self.prefix):
            self.messages.append(record.getMessage())


@contextmanager
def _capture_logs(prefix: str = "pentool", level: int = logging.INFO):
    """Capture stdlib log messages (the pytest logging plugin is disabled: -p no:logging).

    Attaches to the root logger: child loggers created before the ``pentool``
    logger exists have ``root`` as parent and never reach a ``pentool`` handler.
    """
    logger = logging.getLogger()
    handler = _LogCapture(prefix)
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(level)
    try:
        yield handler.messages
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


@contextmanager
def _silent_stub():
    """Accept TCP connections and never answer — forces a client-side timeout."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(5)
    sock.settimeout(0.05)
    port = sock.getsockname()[1]
    stop = threading.Event()
    held: list[socket.socket] = []

    def accept_loop() -> None:
        while not stop.is_set():
            try:
                conn, _addr = sock.accept()
                held.append(conn)  # keep open, never reply
            except socket.timeout:
                continue
            except OSError:
                break

    thread = threading.Thread(target=accept_loop, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        stop.set()
        sock.close()
        for conn in held:
            try:
                conn.close()
            except OSError:
                pass
        thread.join(timeout=5)


class _SlowHandler(http.server.BaseHTTPRequestHandler):
    delay = 0.08

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        time.sleep(self.delay)
        data = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        return None


@contextmanager
def _slow_stub(delay: float = 0.08):
    handler = type("_Slow", (_SlowHandler,), {"delay": delay})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ── S29.1 Repeater: HTTP 500 returns status and body, no exception ─────────────


@pytest.mark.asyncio
async def test_repeater_http_500_returns_status_and_body() -> None:
    from pentool.services.repeater_service import RepeaterService

    service = RepeaterService()
    try:
        with _http_stub(500, b"upstream boom") as base_url:
            raw = f"GET {base_url}/fail HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            resp, elapsed, err = await service.send_request(raw)
    finally:
        await service.close()

    assert err is None
    assert resp is not None
    assert resp.status == 500
    assert "upstream boom" in resp.body
    assert elapsed >= 0


# ── S29.2 Repeater: timeout, then Send usable again ────────────────────────────


@pytest.mark.asyncio
async def test_repeater_timeout_reports_error_and_service_recovers() -> None:
    from pentool.api.repeater_api import RepeaterAPI
    from pentool.core.config import get_config
    from pentool.services.repeater_service import RepeaterService

    cfg = get_config()
    api = RepeaterAPI(db_path=cfg.db_path, timeout=1.0, verify_ssl=False)
    service = RepeaterService(repeater_api=api)
    try:
        with _silent_stub() as silent_url, _capture_logs("pentool.services.repeater_service") as log_messages:
            raw = f"GET {silent_url}/slow HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            started = time.monotonic()
            resp, elapsed, err = await service.send_request(raw)
            duration = time.monotonic() - started

        assert resp is None
        assert err is not None  # aiohttp raises a bare TimeoutError -> err is "" but not None
        assert elapsed >= 0
        assert duration >= 0.5, "the silent stub should have hit the 1 s timeout"
        assert any("request failed" in msg for msg in log_messages), f"timeout not logged: {log_messages!r}"

        # Send is usable again: a subsequent request succeeds.
        with _http_stub(200, b"recovered") as ok_url:
            raw_ok = f"GET {ok_url}/ok HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
            resp2, elapsed2, err2 = await service.send_request(raw_ok)

        assert err2 is None
        assert resp2 is not None
        assert resp2.status == 200
        assert "recovered" in resp2.body
        assert elapsed2 >= 0
    finally:
        await api.close()


# ── S29.3 Scanner: 403 -> 0 findings, status done, reason in the log ───────────


@pytest.mark.asyncio
async def test_scanner_403_yields_no_findings_done_and_logged_reason(tmp_path: Path) -> None:
    pytest.importorskip("pentool.api.scanner_api", reason="PRO scanner module not installed")
    from unittest.mock import patch

    from pentool.api.scanner_api import ScannerAPI

    from pentool.api.spider_api import SpiderAPI
    from pentool.core.db_schema import init_db
    from pentool.core.license import LicenseInfo
    from pentool.services.scan_service import ScanConfig, ScanService

    db_path = str(tmp_path / "scan.db")
    await init_db(db_path)
    bus = EventBus()
    finished_events: list[ScanFinished] = []
    bus.subscribe(ScanFinished, finished_events.append)
    logs: list[str] = []
    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])

    with (
        _http_stub(403, b"Forbidden - your request has been blocked") as base_url,
        patch("pentool.core.license.get_session_license", return_value=pro),
    ):
        url = f"{base_url}/"
        scanner = ScannerAPI(db_path=db_path)
        service = ScanService(scanner, SpiderAPI(), event_bus=bus, on_log=logs.append)
        config = ScanConfig(
            targets=[url],
            seed_requests=[ParsedRequest(method="GET", url=url, headers={"Host": "127.0.0.1"}, body="")],
            check_names=["cors"],
            threads=2,
            db_path=db_path,
            resume=True,
            resume_targets=[url],
            reuse_sitemap=False,
        )
        try:
            with _capture_logs("pentool", logging.INFO) as log_messages:
                findings = await service.run(config)
                is_scanning = scanner.is_scanning()
        finally:
            await scanner.close()

    assert findings == []
    assert is_scanning is False
    assert finished_events, "ScanFinished was not emitted — the scan did not reach status done"
    assert finished_events[-1].stopped_early is False
    assert finished_events[-1].total_findings == 0
    log_text = "\n".join(log_messages + logs).lower()
    assert "waf" in log_text or "blocked" in log_text, f"no 403/blocked reason in the log: {log_text!r}"


# ── S29.4 Intruder: stop during the attack keeps collected results ─────────────


@contextmanager
def _proxy_on_own_loop(tmp_path: Path):
    """A real ProxyServer on its own event loop/thread (mirrors the app's memory engine)."""
    from pentool.modules.proxy import ProxyServer

    proxy = ProxyServer(host="127.0.0.1", port=0, cert_dir=str(tmp_path / "certs"))
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    errors: list[BaseException] = []

    def runner() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(proxy.start())
            ready.set()
            loop.run_forever()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test below
            errors.append(exc)
            ready.set()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    ready.wait(timeout=15)
    if errors:
        raise errors[0]
    try:
        yield proxy, loop, thread
    finally:
        fut = asyncio.run_coroutine_threadsafe(proxy.stop(), loop)
        try:
            fut.result(timeout=10)
        except Exception:
            pass
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()


@pytest.mark.asyncio
async def test_intruder_stop_during_attack_keeps_collected_results(tmp_path: Path) -> None:
    from pentool.api.intruder_api import IntruderAPI
    from pentool.modules.intruder import AttackType, IntruderConfig
    from pentool.services.intruder_service import IntruderService

    bus = EventBus()
    finished_events: list[IntruderFinished] = []
    added_events: list[IntruderResultAdded] = []
    bus.subscribe(IntruderFinished, finished_events.append)
    bus.subscribe(IntruderResultAdded, added_events.append)

    with _slow_stub(0.08) as base_url, _proxy_on_own_loop(tmp_path) as (proxy, _loop, _thread):
        assert proxy.is_running is True
        host = base_url.removeprefix("http://")
        config = IntruderConfig(
            template=f"GET /§F§ HTTP/1.1\r\nHost: {host}\r\n\r\n",
            attack_type=AttackType.SNIPER,
            payload_sets=[[f"p{i}" for i in range(20)]],
            threads=2,
            delay_ms=0,
            timeout=5,
            adaptive=False,
        )
        api = IntruderAPI()
        service = IntruderService(api, event_bus=bus)
        attack_task = asyncio.create_task(service.start_attack(config))

        # Wait until several results have been collected while the attack is running.
        deadline = time.monotonic() + 10.0
        while len(api.get_results()) < 2 and time.monotonic() < deadline:
            await asyncio.sleep(0.02)
        collected_before = list(api.get_results())
        assert len(collected_before) >= 2, "the attack did not collect results before the stop"

        # Stop the proxy during the attack, then stop the attack itself (the
        # header Stop action): the attack must end early and keep what it collected.
        fut = asyncio.run_coroutine_threadsafe(proxy.stop(), _loop)
        await asyncio.to_thread(fut.result, 10)
        assert proxy.is_running is False
        await service.stop()
        results = await asyncio.wait_for(attack_task, timeout=10)

    assert api.is_running is False
    assert api._attack is not None
    assert api._attack._stopped is True
    assert len(results) < 20, "the attack should have stopped before all 20 payloads"
    result_ids = {r.id for r in results}
    assert {r.id for r in collected_before} <= result_ids, "results collected before the stop were lost"
    assert len(api.get_results()) == len(results)
    assert len(added_events) == len(results)
    assert any(e.stopped_early for e in finished_events), f"no stopped-early reason emitted; events={finished_events!r}"
    assert any(e.total_results >= len(collected_before) for e in finished_events)
    assert finished_events[-1].total_results == len(results)
