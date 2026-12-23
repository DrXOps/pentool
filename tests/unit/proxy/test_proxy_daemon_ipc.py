"""Unit tests: proxy/daemon.py — IPC protocol, event fan-out and socket plumbing.

All socket/event-loop boundaries are faked: no AF_UNIX sockets, no real
processes, no network. Deterministic and cross-platform.
"""

from __future__ import annotations

import asyncio
import json
import socket
import types
from datetime import datetime, timezone

import pytest

from pentool.proxy import daemon as daemon_mod
from pentool.proxy.daemon import ProxyDaemon
from pentool.utils.intercepted_request import InterceptedRequest


class _FakeProxy:
    def __init__(self) -> None:
        self.is_running = False
        self.port = 8080
        self.host = "127.0.0.1"
        self.intercept_enabled = False
        self.scope: list[str] = []
        self.enforce_scope = False
        self.match_replace_rules: list = []
        self.calls: list[tuple] = []
        self.start_error: Exception | None = None
        self.status = {"running": False}
        self.requests = []

    async def start(self) -> None:
        self.calls.append(("start",))
        if self.start_error is not None:
            raise self.start_error
        self.is_running = True

    async def stop(self) -> None:
        self.calls.append(("stop",))
        self.is_running = False

    def set_intercept(self, enabled: bool) -> None:
        self.calls.append(("set_intercept", enabled))
        self.intercept_enabled = enabled

    def set_scope(self, hosts: list[str]) -> None:
        self.calls.append(("set_scope", list(hosts)))
        self.scope = list(hosts)

    def is_in_scope(self, host: str) -> bool:
        return host in self.scope or not self.scope

    def set_enforce_scope(self, enabled: bool) -> None:
        self.calls.append(("set_enforce_scope", enabled))
        self.enforce_scope = enabled

    def get_status(self) -> dict:
        return self.status

    def get_requests(self, limit=100, method=None, host=None):
        self.calls.append(("get_requests", limit, method, host))
        return self.requests

    def _find_request(self, request_id: str):
        self.calls.append(("_find_request", request_id))
        if request_id == "missing":
            return None
        return self.requests[0] if self.requests else None

    def forward(self, request_id: str, modified: str | None = None) -> None:
        self.calls.append(("forward", request_id, modified))

    def drop(self, request_id: str) -> None:
        self.calls.append(("drop", request_id))

    def clear_requests(self) -> None:
        self.calls.append(("clear_requests",))

    def replace_requests(self, reqs) -> None:
        self.calls.append(("replace_requests", list(reqs)))


def _make_daemon(proxy: _FakeProxy | None = None) -> ProxyDaemon:
    d = ProxyDaemon(
        "cmd.sock",
        "evt.sock",
        host="127.0.0.1",
        port=8080,
        cert_dir="certs",
        db_path="db.sqlite",
    )
    d._proxy = proxy if proxy is not None else _FakeProxy()
    return d


def _patch_af_unix(monkeypatch) -> None:
    # Windows' socket module has no AF_UNIX constant; the code under test only
    # passes it to a faked socket.socket(), so provide the constant.
    monkeypatch.setattr(daemon_mod.socket, "AF_UNIX", getattr(daemon_mod.socket, "AF_UNIX", 1), raising=False)


class _FakeSock:
    def __init__(self, close_exc: Exception | None = None) -> None:
        self.closed = False
        self.close_exc = close_exc
        self.blocking: bool | None = None

    def setblocking(self, flag: bool) -> None:
        self.blocking = flag

    def close(self) -> None:
        if self.close_exc is not None:
            raise self.close_exc
        self.closed = True


class _FakeLoop:
    def __init__(self, accepts=None, recvs=None) -> None:
        self.accepts = list(accepts or [])
        self.recvs = list(recvs or [])
        self.sent: list[tuple] = []
        self.tasks: list = []
        self.sock_send_exc: Exception | None = None

    async def sock_accept(self, sock):
        item = self.accepts.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def sock_recv(self, conn, n: int) -> bytes:
        item = self.recvs.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def sock_sendall(self, conn, data: bytes) -> None:
        self.sent.append((conn, data))
        if self.sock_send_exc is not None:
            raise self.sock_send_exc

    def create_task(self, coro):
        if hasattr(coro, "close"):
            coro.close()
        self.tasks.append(coro)
        return coro


def _patch_loop(monkeypatch, loop: _FakeLoop) -> _FakeLoop:
    monkeypatch.setattr(daemon_mod.asyncio, "get_running_loop", lambda: loop)
    return loop


# ── _dispatch_inner command coverage ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_dispatch_stop_status_enforce_scope_and_get_status():
    proxy = _FakeProxy()
    d = _make_daemon(proxy)

    resp = await d._dispatch({"cmd": "stop"})
    assert resp == {"ok": True, "running": False}
    assert ("stop",) in proxy.calls

    resp = await d._dispatch({"cmd": "status"})
    assert resp == {
        "ok": True,
        "running": False,
        "port": 8080,
        "host": "127.0.0.1",
        "intercept": False,
        "scope": [],
    }

    resp = await d._dispatch({"cmd": "set_enforce_scope", "enabled": True})
    assert resp == {"ok": True}
    assert proxy.enforce_scope is True

    proxy.status = {"running": True, "custom": 1}
    assert await d._dispatch({"cmd": "get_status"}) == {"ok": True, "status": {"running": True, "custom": 1}}


@pytest.mark.asyncio
async def test_dispatch_custom_headers_valid_and_invalid(monkeypatch):
    calls = []
    monkeypatch.setattr("pentool.utils.custom_headers.set_headers", lambda headers: calls.append(headers))
    d = _make_daemon()

    resp = await d._dispatch({"cmd": "set_custom_headers", "headers": {"X": "1"}})
    assert resp == {"ok": True}
    assert calls == [{"X": "1"}]

    # Non-dict headers are rejected with an error, not passed to set_headers.
    resp = await d._dispatch({"cmd": "set_custom_headers", "headers": ["bad"]})
    assert resp == {"ok": False, "error": "headers must be an object"}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_dispatch_scope_rules_and_requests():
    proxy = _FakeProxy()
    proxy.scope = ["a.test"]
    proxy.requests = [
        types.SimpleNamespace(id="r1", to_dict=lambda: {"id": "r1"}),
    ]
    proxy.match_replace_rules = [types.SimpleNamespace(to_dict=lambda: {"match": "x", "replace": "y"})]
    d = _make_daemon(proxy)

    assert await d._dispatch({"cmd": "is_in_scope", "host": "a.test"}) == {"ok": True, "in_scope": True}
    assert await d._dispatch({"cmd": "is_in_scope", "host": "b.test"}) == {"ok": True, "in_scope": False}

    assert await d._dispatch({"cmd": "get_rules"}) == {
        "ok": True,
        "rules": [{"match": "x", "replace": "y"}],
    }

    resp = await d._dispatch({"cmd": "set_rules", "rules": [{"match": "a", "replace": "b"}]})
    assert resp == {"ok": True}
    rule = proxy.match_replace_rules[0]
    assert rule.match == "a"
    assert rule.replace == "b"

    resp = await d._dispatch({"cmd": "get_requests", "limit": 5, "method": "GET", "host": "a.test"})
    assert resp == {"ok": True, "requests": [{"id": "r1"}]}
    assert ("get_requests", 5, "GET", "a.test") in proxy.calls

    assert await d._dispatch({"cmd": "find_request", "request_id": "r1"}) == {
        "ok": True,
        "request": {"id": "r1"},
    }
    assert await d._dispatch({"cmd": "find_request", "request_id": "missing"}) == {"ok": True, "request": None}


@pytest.mark.asyncio
async def test_dispatch_forward_drop_clear_and_replace_requests():
    proxy = _FakeProxy()
    d = _make_daemon(proxy)

    assert await d._dispatch({"cmd": "forward", "request_id": "r1", "modified": "RAW"}) == {"ok": True}
    assert ("forward", "r1", "RAW") in proxy.calls

    assert await d._dispatch({"cmd": "drop", "request_id": "r2"}) == {"ok": True}
    assert ("drop", "r2") in proxy.calls

    assert await d._dispatch({"cmd": "clear_requests"}) == {"ok": True}
    assert ("clear_requests",) in proxy.calls

    req = InterceptedRequest(
        id="r3",
        method="POST",
        url="http://t.test/api",
        headers={"Host": "t.test"},
        body="a=1",
        timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    resp = await d._dispatch({"cmd": "replace_requests", "requests": [req.to_dict()]})
    assert resp == {"ok": True}
    replaced = proxy.calls[-1][1]
    assert len(replaced) == 1
    assert replaced[0].id == "r3"
    assert replaced[0].method == "POST"


@pytest.mark.asyncio
async def test_dispatch_catches_unexpected_exceptions():
    proxy = _FakeProxy()
    d = _make_daemon(proxy)

    async def _boom():
        raise RuntimeError("stop exploded")

    proxy.stop = _boom
    resp = await d._dispatch({"cmd": "stop"})
    assert resp == {"ok": False, "error": "stop exploded"}


# ── event subscription and fan-out ────────────────────────────────────────────


def test_subscribe_proxy_events_forwards_captured_and_completed(monkeypatch):
    class _FakeBus:
        def __init__(self):
            self.handlers = {}

        def subscribe(self, event_type, handler):
            self.handlers[event_type.__name__] = handler

    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    d = _make_daemon()
    sent: list[tuple[str, dict]] = []
    d.send_event = lambda name, data: sent.append((name, data))

    d._subscribe_proxy_events()
    assert set(bus.handlers) == {"ProxyRequestCaptured", "ProxyRequestCompleted"}

    req = InterceptedRequest(
        id="r1",
        method="GET",
        url="http://t.test/",
        headers={},
        body="",
        timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
    )
    captured = types.SimpleNamespace(request_id="r1", method="GET", url="http://t.test/", host="t.test", request=req)
    bus.handlers["ProxyRequestCaptured"](captured)
    assert sent[0][0] == "captured"
    assert sent[0][1]["request_id"] == "r1"
    assert sent[0][1]["request"]["method"] == "GET"

    completed = types.SimpleNamespace(request_id="r1", status_code="200", request=req)
    bus.handlers["ProxyRequestCompleted"](completed)
    assert sent[1][0] == "completed"
    assert sent[1][1]["status_code"] == 200
    assert sent[1][1]["request"]["url"] == "http://t.test/"

    # Handler failures while building the payload fall back to {"request": None}.
    class _BadEvent:
        request = None

        @property
        def request_id(self):
            raise RuntimeError("broken event")

    bus.handlers["ProxyRequestCaptured"](_BadEvent())
    assert sent[2] == ("captured", {"request": None})
    bus.handlers["ProxyRequestCompleted"](_BadEvent())
    assert sent[3] == ("completed", {"request": None})


def test_subscribe_proxy_events_subscription_failure_is_logged(monkeypatch):
    def _boom():
        raise RuntimeError("bus unavailable")

    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", _boom)
    d = _make_daemon()
    d._subscribe_proxy_events()  # must not raise
    assert not hasattr(d, "_captured_handler")


def test_send_event_encodes_and_queues_for_all_clients():
    d = _make_daemon()
    q1: asyncio.Queue = asyncio.Queue()
    q2: asyncio.Queue = asyncio.Queue()
    d._event_queues = {"c1": q1, "c2": q2}

    d.send_event("captured", {"request_id": "r1"})
    payload = q1.get_nowait()
    assert payload.endswith(b"\n")
    msg = json.loads(payload)
    assert msg == {"kind": "event", "name": "captured", "data": {"request_id": "r1"}}
    assert q2.get_nowait() == payload


def test_send_event_unserializable_data_is_dropped():
    d = _make_daemon()
    q: asyncio.Queue = asyncio.Queue()
    d._event_queues = {"c1": q}
    d.send_event("captured", {"bad": {1, 2}})  # set is not JSON-serializable
    assert q.empty()


def test_send_event_queue_full_drops_oldest_and_counts():
    d = _make_daemon()
    d._event_queue_max = 1
    q: asyncio.Queue = asyncio.Queue(maxsize=1)
    q.put_nowait(b"old\n")
    d._event_queues = {"c1": q}

    d.send_event("captured", {"n": 2})
    assert d._event_dropped["count"] == 1
    payload = q.get_nowait()
    assert json.loads(payload)["data"] == {"n": 2}
    assert q.empty()


def test_send_event_queue_failure_does_not_raise():
    d = _make_daemon()
    calls = []

    class _BrokenQueue:
        def put_nowait(self, payload):
            calls.append(payload)
            raise RuntimeError("queue broken")

    d._event_queues = {"c1": _BrokenQueue()}
    d.send_event("captured", {"n": 1})  # logged, not raised
    assert len(calls) == 1
    assert b'"n": 1' in calls[0]
    assert d._event_dropped["count"] == 0


def test_send_event_queue_race_handles_empty_and_still_full():
    d = _make_daemon()

    class _EmptyRaceQueue:
        """put_nowait is briefly full, then get_nowait finds it empty (consumer raced)."""

        def __init__(self):
            self.put_calls = 0

        def put_nowait(self, payload):
            self.put_calls += 1
            if self.put_calls == 1:
                raise asyncio.QueueFull()
            self.payload = payload

        def get_nowait(self):
            raise asyncio.QueueEmpty()

    q = _EmptyRaceQueue()
    d._event_queues = {"c1": q}
    d.send_event("captured", {"n": 1})
    assert d._event_dropped["count"] == 1
    assert q.payload == (json.dumps({"kind": "event", "name": "captured", "data": {"n": 1}}) + "\n").encode()

    class _StillFullQueue:
        """put_nowait stays full after get_nowait — the newest event is dropped too."""

        def __init__(self):
            self.put_calls = 0

        def put_nowait(self, payload):
            self.put_calls += 1
            raise asyncio.QueueFull()

        def get_nowait(self):
            return b"old\n"

    q2 = _StillFullQueue()
    d._event_queues = {"c2": q2}
    d.send_event("captured", {"n": 2})
    assert d._event_dropped["count"] == 2
    assert q2.put_calls == 2


# ── socket/accept/read/write plumbing ─────────────────────────────────────────


def test_bind_listener_removes_stale_socket_and_configures(monkeypatch):
    _patch_af_unix(monkeypatch)
    created = []

    class _Sock:
        def bind(self, path):
            self.bound = path

        def listen(self, backlog):
            self.backlog = backlog

        def setblocking(self, flag):
            self.blocking = flag

    def _socket(family, type_):
        s = _Sock()
        created.append((family, type_, s))
        return s

    monkeypatch.setattr(daemon_mod.os.path, "exists", lambda path: True)
    removed = []
    monkeypatch.setattr(daemon_mod.os, "unlink", lambda path: removed.append(path))
    monkeypatch.setattr(daemon_mod.socket, "socket", _socket)
    d = _make_daemon()
    sock = d._bind_listener("cmd.sock")
    assert removed == ["cmd.sock"]
    assert created[0][0] == socket.AF_UNIX
    assert sock.bound == "cmd.sock"
    assert sock.backlog == 16
    assert sock.blocking is False


def test_bind_listener_unlink_and_bind_errors(monkeypatch):
    _patch_af_unix(monkeypatch)
    removed = []

    def _unlink_boom(path):
        removed.append(path)
        raise OSError("nope")

    monkeypatch.setattr(daemon_mod.os.path, "exists", lambda path: True)
    monkeypatch.setattr(daemon_mod.os, "unlink", _unlink_boom)

    class _BindBoomSock:
        def bind(self, path):
            raise OSError("address in use")

    monkeypatch.setattr(daemon_mod.socket, "socket", lambda *a: _BindBoomSock())
    d = _make_daemon()
    with pytest.raises(RuntimeError, match="could not bind cmd.sock: address in use"):
        d._bind_listener("cmd.sock")
    assert removed == ["cmd.sock"]


def test_start_listeners_schedule_accept_loops(monkeypatch):
    d = _make_daemon()
    cmd_sock, evt_sock = _FakeSock(), _FakeSock()
    bound = []
    monkeypatch.setattr(
        d, "_bind_listener", lambda path: bound.append(path) or (cmd_sock if path == "cmd.sock" else evt_sock)
    )

    tasks = []

    def _ensure_future(coro, *args, **kwargs):
        coro.close()
        tasks.append(coro)
        return f"task-{len(tasks)}"

    monkeypatch.setattr(daemon_mod.asyncio, "ensure_future", _ensure_future)
    d._start_listener()
    d._start_event_listener()
    assert bound == ["cmd.sock", "evt.sock"]
    assert d._sock is cmd_sock
    assert d._evt_sock is evt_sock
    assert d._command_listen_task == "task-1"
    assert d._event_listen_task == "task-2"
    assert len(tasks) == 2


@pytest.mark.asyncio
async def test_accept_loop_registers_command_and_event_clients(monkeypatch):
    loop = _FakeLoop(accepts=[(_FakeSock(), None), (_FakeSock(), None), asyncio.CancelledError()])
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    clients: set = set()
    event_clients: set = set()

    with pytest.raises(asyncio.CancelledError):
        await d._accept_loop(loop, clients, d._handle_cmd_client)
    assert len(clients) == 2
    assert all(c.blocking is False for c in clients)

    loop2 = _FakeLoop(accepts=[(_FakeSock(), None), asyncio.CancelledError()])
    _patch_loop(monkeypatch, loop2)
    with pytest.raises(asyncio.CancelledError):
        await d._accept_loop(loop2, event_clients, d._handle_evt_client, register_evt=True)
    assert len(event_clients) == 1
    conn = next(iter(event_clients))
    assert conn in d._event_queues
    assert len(d._event_writer_tasks) >= 1


@pytest.mark.asyncio
async def test_handle_evt_client_cleans_up_on_eof(monkeypatch):
    conn = _FakeSock()
    loop = _FakeLoop(recvs=[b"ignored", b""])
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    q: asyncio.Queue = asyncio.Queue()
    d._event_queues[conn] = q
    d._event_clients.add(conn)

    await d._handle_evt_client(conn, q)
    assert conn.closed is True
    assert conn not in d._event_queues
    assert conn not in d._event_clients


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionResetError("reset"), BrokenPipeError("pipe"), EOFError()])
async def test_handle_evt_client_expected_disconnect_errors(monkeypatch, error):
    conn = _FakeSock()
    loop = _FakeLoop(recvs=[error])
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    d._event_clients.add(conn)
    await d._handle_evt_client(conn, None)
    assert conn.closed is True
    assert conn not in d._event_clients


@pytest.mark.asyncio
async def test_handle_evt_client_unexpected_and_close_errors(monkeypatch):
    conn = _FakeSock(close_exc=OSError("close failed"))
    loop = _FakeLoop(recvs=[ValueError("unexpected")])
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    d._event_clients.add(conn)
    await d._handle_evt_client(conn, None)  # logs debug, swallows close failure
    assert conn not in d._event_clients


@pytest.mark.asyncio
async def test_event_writer_drains_queue_and_stops_on_send_error(monkeypatch):
    conn = _FakeSock()
    loop = _FakeLoop()
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()

    q: asyncio.Queue = asyncio.Queue()
    q.put_nowait(b"one\n")
    q.put_nowait(b"two\n")
    d._event_queues[conn] = q
    loop.sock_send_exc = OSError("peer gone")
    await d._event_writer(conn, q)
    assert loop.sent == [(conn, b"one\n")]
    assert conn not in d._event_queues


@pytest.mark.asyncio
async def test_event_writer_cancelled_pops_queue(monkeypatch):
    conn = _FakeSock()
    loop = _FakeLoop()
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    d._event_queues[conn] = asyncio.Queue()

    async def _cancel():
        raise asyncio.CancelledError()

    q = types.SimpleNamespace(get=_cancel)

    with pytest.raises(asyncio.CancelledError):
        await d._event_writer(conn, q)
    assert conn not in d._event_queues


@pytest.mark.asyncio
async def test_handle_cmd_client_processes_json_lines_and_skips_blanks(monkeypatch):
    conn = _FakeSock()
    loop = _FakeLoop(
        recvs=[
            b'{"cmd": "stat',
            b'us"}\n\n{"cmd": "nonsense"}\n',
            b"",
        ]
    )
    _patch_loop(monkeypatch, loop)
    d = _make_daemon()
    d._clients.add(conn)
    await d._handle_cmd_client(conn)

    assert len(loop.sent) == 2
    first = json.loads(loop.sent[0][1])
    second = json.loads(loop.sent[1][1])
    assert first == {
        "ok": True,
        "running": False,
        "port": 8080,
        "host": "127.0.0.1",
        "intercept": False,
        "scope": [],
    }
    assert second == {"ok": False, "error": "unknown cmd: nonsense"}
    assert conn.closed is True
    assert conn not in d._clients


@pytest.mark.asyncio
async def test_handle_cmd_client_handles_disconnect_errors(monkeypatch):
    d = _make_daemon()

    for error in (ConnectionResetError("reset"), BrokenPipeError("pipe"), EOFError()):
        conn = _FakeSock()
        d._clients.add(conn)
        _patch_loop(monkeypatch, _FakeLoop(recvs=[error]))
        await d._handle_cmd_client(conn)
        assert conn.closed is True
        assert conn not in d._clients

    conn = _FakeSock(close_exc=OSError("close failed"))
    d._clients.add(conn)
    _patch_loop(monkeypatch, _FakeLoop(recvs=[ValueError("bad line")]))
    await d._handle_cmd_client(conn)  # logs debug, swallows close error
    assert conn not in d._clients


# ── run_forever / main ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_run_forever_wires_proxy_listeners_and_stops_on_cancel(monkeypatch):
    created_proxies = []

    class _StubProxyServer:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            created_proxies.append(self)

    monkeypatch.setattr("pentool.modules.proxy.ProxyServer", _StubProxyServer)
    monkeypatch.setattr("pentool.services.custom_header.load_and_apply", lambda db: None)

    async def _sleep_forever(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(daemon_mod.asyncio, "sleep", _sleep_forever)

    d = _make_daemon()
    called = []
    monkeypatch.setattr(d, "_start_listener", lambda: called.append("cmd_listener"))
    monkeypatch.setattr(d, "_start_event_listener", lambda: called.append("evt_listener"))
    monkeypatch.setattr(d, "_subscribe_proxy_events", lambda: called.append("subscribe"))
    await d.run_forever()
    assert called == ["cmd_listener", "evt_listener", "subscribe"]
    assert len(created_proxies) == 1
    assert created_proxies[0].kwargs == {
        "host": "127.0.0.1",
        "port": 8080,
        "cert_dir": "certs",
        "db_path": "db.sqlite",
    }
    assert d._proxy is created_proxies[0]


@pytest.mark.asyncio
async def test_run_forever_swallows_custom_header_error(monkeypatch):
    async def _load_boom(_db):
        raise RuntimeError("header load failed")

    monkeypatch.setattr("pentool.services.custom_header.load_and_apply", _load_boom)
    monkeypatch.setattr("pentool.modules.proxy.ProxyServer", lambda **kwargs: _FakeProxy())

    async def _sleep_forever(_seconds):
        raise asyncio.CancelledError()

    monkeypatch.setattr(daemon_mod.asyncio, "sleep", _sleep_forever)
    d = _make_daemon()
    monkeypatch.setattr(d, "_start_listener", lambda: None)
    monkeypatch.setattr(d, "_start_event_listener", lambda: None)
    monkeypatch.setattr(d, "_subscribe_proxy_events", lambda: None)
    await d.run_forever()
    assert isinstance(d._proxy, _FakeProxy)


def test_main_parses_args_and_runs_daemon(monkeypatch):
    captured = {}

    class _StubDaemon:
        def __init__(self, socket_path, event_socket, **kwargs):
            captured["socket"] = socket_path
            captured["event_socket"] = event_socket
            captured["kwargs"] = kwargs

        async def run_forever(self):
            return None

    monkeypatch.setattr(daemon_mod, "ProxyDaemon", _StubDaemon)
    monkeypatch.setattr(daemon_mod.asyncio, "run", lambda coro: coro.close())
    daemon_mod.main(
        [
            "--socket",
            "/tmp/cmd.sock",
            "--event-socket",
            "/tmp/evt.sock",
            "--host",
            "0.0.0.0",
            "--port",
            "9099",
            "--cert-dir",
            "/tmp/certs",
            "--db",
            "/tmp/db.sqlite",
        ]
    )
    assert captured == {
        "socket": "/tmp/cmd.sock",
        "event_socket": "/tmp/evt.sock",
        "kwargs": {"host": "0.0.0.0", "port": 9099, "cert_dir": "/tmp/certs", "db_path": "/tmp/db.sqlite"},
    }
