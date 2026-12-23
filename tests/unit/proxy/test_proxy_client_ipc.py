"""Unit tests: proxy/client.py — daemon protocol, status cache and event re-emit.

No real sockets, processes or network: socket/subprocess/psutil/thread
boundaries are faked so the tests are deterministic and cross-platform.
"""

from __future__ import annotations

import io
import socket
import sys
import time
import types
from unittest.mock import MagicMock

import pytest

from pentool.proxy import client as client_mod
from pentool.proxy.client import ProxyClient


def _client() -> ProxyClient:
    return ProxyClient(host="127.0.0.1", port=1234)


def _with_sock(recv_result=b'{"ok": true}\n') -> ProxyClient:
    c = _client()
    sock = MagicMock()
    sock.recv.return_value = recv_result
    c._cmd_sock = sock
    return c


class _FakeThread:
    def __init__(self, target=None, daemon=None, name=None):
        self.target = target
        self.daemon = daemon
        self.name = name
        self.started = False

    def start(self):
        self.started = True

    def is_alive(self):
        return self.started


class _FakeBus:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


# ── module helpers ────────────────────────────────────────────────────────────


def test_time_sleep_delegates_to_time(monkeypatch):
    calls = []
    monkeypatch.setattr(time, "sleep", lambda seconds: calls.append(seconds))
    assert client_mod.time_sleep(0.02) is None
    assert calls == [0.02]


# ── start() lifecycle ─────────────────────────────────────────────────────────


def _start_mocks(monkeypatch, tmp_path, commands=None, prefs=None):
    state = {"spawned": [], "killed": 0, "reader": 0, "cmds": []}

    run_dir = tmp_path / "proxy-run"

    def _mkdtemp(prefix=""):
        run_dir.mkdir(exist_ok=True)
        return str(run_dir)

    monkeypatch.setattr(client_mod.tempfile, "mkdtemp", _mkdtemp)

    class _FakePopen:
        def __init__(self, cmd, **kwargs):
            self.cmd = cmd
            self.kwargs = kwargs
            self.terminated = False
            self.waited = False
            self.killed = False
            self.poll_value = None
            state["spawned"].append(self)

        def poll(self):
            return self.poll_value

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            self.waited = True

        def kill(self):
            self.killed = True

    monkeypatch.setattr(client_mod.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr("pentool.proxy.client.get_headers", lambda: {"X-Custom": "1"})
    cmd_sock, evt_sock = MagicMock(), MagicMock()
    monkeypatch.setattr(
        ProxyClient,
        "_wait_socket",
        lambda self, path: cmd_sock if path.endswith("proxy.sock") else evt_sock,
    )

    def _fake_start_reader(self):
        state["reader"] += 1
        self._reader = _FakeThread(name="proxy-events")

    monkeypatch.setattr(ProxyClient, "_start_reader", _fake_start_reader)

    def _fake_kill(self):
        state["killed"] += 1

    monkeypatch.setattr(ProxyClient, "_kill_stale_daemon", _fake_kill)

    default_responses = {
        "start": {"ok": True, "running": True, "port": 9090, "host": "h.test", "intercept": False, "scope": []},
        "status": {"ok": True, "running": True, "port": 9090, "host": "h.test", "intercept": True, "scope": ["s.test"]},
        "set_custom_headers": {"ok": True},
    }
    if commands:
        default_responses.update(commands)

    def _fake_command(self, cmd):
        state["cmds"].append(cmd)
        name = cmd.get("cmd")
        if callable(default_responses.get(name)):
            return default_responses[name](cmd)
        return default_responses.get(name, {"ok": True})

    monkeypatch.setattr(ProxyClient, "_command", _fake_command)
    return state, cmd_sock, evt_sock


def test_start_spawns_daemon_wires_sockets_and_pushes_prefs(monkeypatch, tmp_path):
    state, cmd_sock, evt_sock = _start_mocks(monkeypatch, tmp_path)
    c = _client()
    c.intercept_enabled = True
    c.scope = ["pre.test"]
    c._custom_headers = {"X-Project": "1"}

    c.start()

    assert state["killed"] == 1
    assert state["reader"] == 1
    assert len(state["spawned"]) == 1
    proc = state["spawned"][0]
    assert proc.cmd[:3] == [sys.executable, "-m", "pentool.proxy.daemon"]
    assert any(arg.endswith("proxy.sock") for arg in proc.cmd)
    assert any(arg.endswith("events.sock") for arg in proc.cmd)
    assert c._cmd_sock is cmd_sock
    assert c._evt_sock is evt_sock
    assert c._cmd_sock_path.endswith("proxy.sock")
    assert c._evt_sock_path.endswith("events.sock")
    assert c.port == 9090 and c.host == "h.test"
    assert c.intercept_enabled is True
    assert c.scope == ["s.test"]

    cmds = state["cmds"]
    assert cmds[0] == {"cmd": "start"}
    assert cmds[1] == {"cmd": "status"}
    assert {"cmd": "set_intercept", "enabled": True} in cmds
    # The live status reply refreshed the cached scope before the push.
    assert {"cmd": "set_scope", "hosts": ["s.test"]} in cmds
    assert {"cmd": "set_custom_headers", "headers": {"X-Project": "1"}} in cmds


def test_start_uses_get_headers_when_no_cached_headers(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(monkeypatch, tmp_path)
    c = _client()
    c.start()
    assert {"cmd": "set_custom_headers", "headers": {"X-Custom": "1"}} in state["cmds"]
    assert c._custom_headers == {"X-Custom": "1"}


def test_start_returns_immediately_when_already_running(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(monkeypatch, tmp_path)
    c = _client()
    c._proc = types.SimpleNamespace(poll=lambda: None)
    c._running = True
    c.start()
    assert state["spawned"] == []
    assert state["cmds"] == []


def test_start_failure_from_start_command_cleans_up(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(
        monkeypatch, tmp_path, commands={"start": {"ok": False, "error": "Address already in use"}}
    )
    c = _client()
    with pytest.raises(RuntimeError, match="proxy start failed: Address already in use"):
        c.start()
    assert c._proc is None
    assert state["spawned"][0].terminated is True


def test_start_missing_command_socket_raises_and_cleans_up(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(monkeypatch, tmp_path)
    monkeypatch.setattr(ProxyClient, "_wait_socket", lambda self, path: None)
    c = _client()
    with pytest.raises(RuntimeError, match="did not come up on its command socket"):
        c.start()
    assert c._proc is None
    assert state["spawned"][0].terminated is True


def test_start_missing_event_socket_raises_and_cleans_up(monkeypatch, tmp_path):
    state, cmd_sock, _ = _start_mocks(monkeypatch, tmp_path)
    monkeypatch.setattr(
        ProxyClient,
        "_wait_socket",
        lambda self, path: cmd_sock if path.endswith("proxy.sock") else None,
    )
    c = _client()
    with pytest.raises(RuntimeError, match="did not come up on its event socket"):
        c.start()
    assert c._proc is None
    assert state["spawned"][0].terminated is True


def test_start_swallows_pref_push_errors(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(
        monkeypatch,
        tmp_path,
        commands={"set_custom_headers": lambda cmd: (_ for _ in ()).throw(RuntimeError("push failed"))},
    )
    c = _client()
    c.intercept_enabled = True
    c.scope = ["pre.test"]
    c.start()  # custom-header push error is logged, not fatal
    assert state["reader"] == 1
    assert state["cmds"][0] == {"cmd": "start"}


def test_start_swallows_intercept_and_scope_push_exceptions(monkeypatch, tmp_path):
    state, _, _ = _start_mocks(monkeypatch, tmp_path)

    def _boom(_value):
        raise RuntimeError("pref setter exploded")

    c = _client()
    c.intercept_enabled = True
    c.scope = ["pre.test"]
    # start()'s own defensive try/except around the pref push must survive a
    # setter that raises before/without its internal command guard.
    monkeypatch.setattr(c, "set_intercept", _boom)
    monkeypatch.setattr(c, "set_scope", _boom)
    c.start()
    assert state["reader"] == 1
    assert {"cmd": "start"} in state["cmds"]


# ── stale daemon cleanup ──────────────────────────────────────────────────────


def _install_fake_psutil(monkeypatch, connections=None, process_factory=None, net_error=None):
    class _NoSuchProcess(Exception):
        pass

    class _AccessDenied(Exception):
        pass

    mod = types.ModuleType("psutil")
    mod.NoSuchProcess = _NoSuchProcess
    mod.AccessDenied = _AccessDenied

    def _net_connections(kind="inet"):
        if net_error is not None:
            raise net_error
        return list(connections or [])

    mod.net_connections = _net_connections
    mod.Process = process_factory or (lambda pid: types.SimpleNamespace(cmdline=lambda: []))
    monkeypatch.setitem(sys.modules, "psutil", mod)
    return mod


def _install_fake_probe_sockets(monkeypatch, fail_sequence=None):
    """Fake TCP probe sockets for _port_is_free; fail_sequence[i] True -> bind raises OSError."""
    outcomes = list(fail_sequence or [])
    created = []

    class _ProbeSocket:
        def __init__(self):
            self.closed = False
            self.bound = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True
            return False

        def bind(self, addr):
            fail = outcomes.pop(0) if outcomes else False
            if fail:
                raise OSError("address already in use")
            self.bound = addr

    def _factory(*args):
        sock = _ProbeSocket()
        created.append(sock)
        return sock

    monkeypatch.setattr(client_mod.socket, "socket", _factory)
    return created


def test_port_is_free_true_when_bind_succeeds(monkeypatch):
    sockets = _install_fake_probe_sockets(monkeypatch)
    c = _client()
    assert c._port_is_free() is True
    assert len(sockets) == 1
    assert sockets[0].bound == ("127.0.0.1", 1234)
    assert sockets[0].closed is True


def test_port_is_free_false_when_bind_fails(monkeypatch):
    sockets = _install_fake_probe_sockets(monkeypatch, fail_sequence=[True])
    c = _client()
    assert c._port_is_free() is False
    assert sockets[0].bound is None
    assert sockets[0].closed is True


def test_kill_stale_daemon_kills_matching_proxy_daemon(monkeypatch):
    conn = types.SimpleNamespace(status="LISTEN", laddr=types.SimpleNamespace(port=1234), pid=42)
    proc = types.SimpleNamespace(cmdline=lambda: ["python", "-m", "pentool.proxy.daemon"])
    _install_fake_psutil(monkeypatch, connections=[conn], process_factory=lambda pid: proc)
    probes = _install_fake_probe_sockets(monkeypatch)
    killed = []
    monkeypatch.setattr(client_mod.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    c = _client()
    c._kill_stale_daemon()
    assert killed == [(42, client_mod.signal.SIGTERM)]
    # Port became free on the first check, so the wait loop broke immediately.
    assert len(probes) == 1
    assert probes[0].closed is True


def test_kill_stale_daemon_breaks_when_process_disappears(monkeypatch):
    conn = types.SimpleNamespace(status="LISTEN", laddr=types.SimpleNamespace(port=1234), pid=42)
    calls = {"process": 0}

    class _NoSuch(Exception):
        pass

    class _FakeProcess:
        def cmdline(self):
            return ["python", "-m", "pentool.proxy.daemon"]

    def _proc(pid):
        calls["process"] += 1
        if calls["process"] == 1:
            return _FakeProcess()
        raise _NoSuch("gone")

    mod = _install_fake_psutil(monkeypatch, connections=[conn], process_factory=_proc)
    mod.NoSuchProcess = _NoSuch
    probes = _install_fake_probe_sockets(monkeypatch, fail_sequence=[True])
    killed = []
    monkeypatch.setattr(client_mod.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    c = _client()
    c._kill_stale_daemon()
    assert killed == [42]
    assert calls["process"] == 2  # scan lookup + one confirmation check
    assert len(probes) == 1
    assert probes[0].closed is True


def test_kill_stale_daemon_loops_while_port_busy_then_breaks(monkeypatch):
    conn = types.SimpleNamespace(status="LISTEN", laddr=types.SimpleNamespace(port=1234), pid=42)
    calls = {"process": 0}

    class _FakeProcess:
        def cmdline(self):
            return ["python", "-m", "pentool.proxy.daemon"]

    def _proc(pid):
        calls["process"] += 1
        return _FakeProcess()

    _install_fake_psutil(monkeypatch, connections=[conn], process_factory=_proc)
    probes = _install_fake_probe_sockets(monkeypatch, fail_sequence=[True, True, False])
    killed = []
    sleeps = []
    monkeypatch.setattr(client_mod.os, "kill", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(time, "sleep", lambda s: sleeps.append(s))
    c = _client()
    c._kill_stale_daemon()
    assert killed == [42]
    assert calls["process"] == 3  # scan + two confirmation checks
    assert len(probes) == 3
    assert len(sleeps) == 3
    assert all(s == 0.02 for s in sleeps)
    assert all(p.closed for p in probes)


def test_kill_stale_daemon_ignores_unrelated_and_missing_processes(monkeypatch):
    conns = [
        types.SimpleNamespace(status="LISTEN", laddr=types.SimpleNamespace(port=1234), pid=1),
        types.SimpleNamespace(status="ESTABLISHED", laddr=types.SimpleNamespace(port=1234), pid=2),
        types.SimpleNamespace(status="LISTEN", laddr=types.SimpleNamespace(port=9999), pid=3),
    ]

    class _NoSuch(Exception):
        pass

    def _proc(pid):
        raise _NoSuch("gone")

    mod = _install_fake_psutil(monkeypatch, connections=conns, process_factory=_proc)
    mod.NoSuchProcess = _NoSuch
    killed = []
    monkeypatch.setattr(client_mod.os, "kill", lambda pid, sig: killed.append(pid))
    c = _client()
    c._kill_stale_daemon()
    assert killed == []


def test_kill_stale_daemon_handles_access_denied_and_generic_errors(monkeypatch):
    class _Denied(Exception):
        pass

    class _NoSuch(Exception):
        pass

    scans = {"count": 0}
    mod = _install_fake_psutil(monkeypatch, net_error=_Denied("denied"))
    mod.AccessDenied = _Denied
    original_scan = mod.net_connections

    def _counting_scan(kind="inet"):
        scans["count"] += 1
        return original_scan(kind)

    mod.net_connections = _counting_scan
    c = _client()
    c._kill_stale_daemon()  # warning only

    mod2 = _install_fake_psutil(monkeypatch, net_error=ValueError("unexpected"))
    mod2.NoSuchProcess = _NoSuch
    original_scan2 = mod2.net_connections
    mod2.net_connections = lambda kind="inet": scans.__setitem__("count", scans["count"] + 1) or original_scan2(kind)
    c._kill_stale_daemon()  # debug only
    assert scans["count"] == 2


# ── _wait_socket ──────────────────────────────────────────────────────────────


def test_wait_socket_returns_none_after_deadline(monkeypatch):
    monkeypatch.setattr(client_mod.os.path, "exists", lambda path: False)
    calls = []
    monkeypatch.setattr(client_mod, "time_sleep", lambda s: calls.append(s))
    c = _client()
    assert c._wait_socket("/tmp/missing.sock") is None
    assert len(calls) >= 500
    assert all(s == 0.02 for s in calls)


def test_wait_socket_connects_on_second_attempt(monkeypatch):
    monkeypatch.setattr(client_mod.socket, "AF_UNIX", getattr(client_mod.socket, "AF_UNIX", 1), raising=False)
    monkeypatch.setattr(client_mod.os.path, "exists", lambda path: True)
    monkeypatch.setattr(client_mod, "time_sleep", lambda s: None)
    attempts = {"count": 0}

    class _Sock:
        def settimeout(self, value):
            self.timeout = value

        def connect(self, path):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OSError("not ready")

    created = []
    monkeypatch.setattr(client_mod.socket, "socket", lambda *a: created.append(_Sock()) or created[-1])
    c = _client()
    sock = c._wait_socket("/tmp/cmd.sock")
    assert sock is created[-1]
    assert sock.timeout == 0.25
    assert attempts["count"] == 2


# ── reader thread ─────────────────────────────────────────────────────────────


def test_start_reader_skips_when_alive_and_creates_thread(monkeypatch):
    c = _client()
    c._reader = _FakeThread()
    c._reader.start()
    c._start_reader()
    assert c._reader.started is True

    c2 = _client()
    monkeypatch.setattr(client_mod.threading, "Thread", _FakeThread)
    c2._start_reader()
    assert isinstance(c2._reader, _FakeThread)
    assert c2._reader.started is True
    assert c2._reader.name == "proxy-events"
    assert c2._reader.daemon is True


def test_reader_loop_parses_lines_and_skips_bad_json(monkeypatch):
    c = _client()
    sock = MagicMock()
    chunks = [
        b'{"kind": "event", "name": "captured", "data": {"request_id": "r1"}}\nnot-json\n\n',
        b'{"kind": "event", "name": "completed", "data": {}}\n',
        b"",
    ]
    sock.recv.side_effect = chunks
    c._evt_sock = sock
    handled = []
    c._handle_event = handled.append
    c._reader_loop()
    assert handled == [
        {"kind": "event", "name": "captured", "data": {"request_id": "r1"}},
        {"kind": "event", "name": "completed", "data": {}},
    ]
    assert c._reader_stop.is_set()
    sock.settimeout.assert_called_once_with(0.25)


def test_reader_loop_timeout_continues_then_empty_chunk_breaks(monkeypatch):
    c = _client()
    sock = MagicMock()
    calls = {"n": 0}

    def _recv(_n):
        calls["n"] += 1
        if calls["n"] == 1:
            raise socket.timeout()
        return b""

    sock.recv.side_effect = _recv
    c._evt_sock = sock
    handled = []
    c._handle_event = handled.append
    c._reader_loop()
    assert handled == []
    assert calls["n"] == 2
    assert c._reader_stop.is_set()


def test_reader_loop_breaks_on_oserror_and_handles_setup_error(monkeypatch):
    c = _client()
    sock = MagicMock()
    sock.recv.side_effect = OSError("closed")
    c._evt_sock = sock
    c._reader_loop()
    assert c._reader_stop.is_set()

    c2 = _client()
    bad_sock = MagicMock()
    bad_sock.recv.side_effect = RuntimeError("unexpected reader failure")
    c2._evt_sock = bad_sock
    c2._reader_loop()  # outer except logs debug, finally sets stop
    assert c2._reader_stop.is_set()

    c3 = _client()
    c3._reader_loop()  # no socket -> immediate return


# ── _handle_event ─────────────────────────────────────────────────────────────


def _req_dict(**overrides):
    data = {
        "id": "req-1",
        "method": "POST",
        "url": "http://t.test/login",
        "headers": {"Host": "t.test"},
        "body": "a=1",
        "timestamp": "2026-01-02T00:00:00+00:00",
        "state": "forwarded",
        "was_modified": True,
    }
    data.update(overrides)
    return data


def test_handle_event_ignores_non_event(monkeypatch):
    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    c = _client()
    c._handle_event({"kind": "reply", "name": "captured"})
    assert bus.events == []


def test_handle_event_emits_captured_and_completed(monkeypatch):
    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    c = _client()

    c._handle_event(
        {
            "kind": "event",
            "name": "captured",
            "data": {
                "request_id": "rid-1",
                "method": "POST",
                "url": "http://t.test/login",
                "host": "t.test",
                "request": _req_dict(),
            },
        }
    )
    assert len(bus.events) == 1
    evt = bus.events[0]
    assert evt.request_id == "rid-1"
    assert evt.method == "POST"
    assert evt.url == "http://t.test/login"
    assert evt.host == "t.test"
    assert evt.request is not None
    assert evt.request.id == "req-1"

    c._handle_event(
        {
            "kind": "event",
            "name": "completed",
            "data": {"request_id": "rid-2", "status_code": "201", "request": _req_dict(id="req-2")},
        }
    )
    evt2 = bus.events[1]
    assert evt2.request_id == "rid-2"
    assert evt2.status_code == 201
    assert evt2.request.id == "req-2"


def test_handle_event_falls_back_to_request_fields(monkeypatch):
    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    c = _client()

    c._handle_event(
        {
            "kind": "event",
            "name": "captured",
            "data": {"request": _req_dict(id="from-req", method="PUT", url="http://t.test/upload")},
        }
    )
    evt = bus.events[0]
    assert evt.request_id == "from-req"
    assert evt.method == "PUT"
    assert evt.url == "http://t.test/upload"
    assert evt.host == ""

    c._handle_event({"kind": "event", "name": "completed", "data": {"request": _req_dict(id="done-req")}})
    evt2 = bus.events[1]
    assert evt2.request_id == "done-req"
    assert evt2.status_code == 0


def test_handle_event_without_request_object(monkeypatch):
    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    c = _client()
    c._handle_event({"kind": "event", "name": "captured", "data": {}})
    evt = bus.events[0]
    assert evt.request is None
    assert evt.request_id == ""
    assert evt.method == ""
    assert evt.url == ""


def test_handle_event_swallows_from_dict_and_import_errors(monkeypatch):
    bus = _FakeBus()
    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: bus)
    c = _client()

    def _boom(_data):
        raise ValueError("bad request payload")

    monkeypatch.setattr("pentool.utils.intercepted_request.InterceptedRequest.from_dict", _boom)
    c._handle_event({"kind": "event", "name": "captured", "data": {"request": _req_dict()}})
    assert bus.events[0].request is None

    monkeypatch.setitem(sys.modules, "pentool.utils.intercepted_request", None)
    c._handle_event({"kind": "event", "name": "captured", "data": {"request": _req_dict()}})
    assert bus.events[1].request is None


def test_handle_event_swallows_reemit_failure(monkeypatch):
    state = {"attempts": 0}

    def _boom():
        state["attempts"] += 1
        raise RuntimeError("bus down")

    monkeypatch.setattr("pentool.core.event_bus.get_event_bus", _boom)
    c = _client()
    c._handle_event({"kind": "event", "name": "captured", "data": {}})
    assert state["attempts"] == 1


# ── stop / cleanup / __del__ ──────────────────────────────────────────────────


def test_stop_sends_command_and_always_cleans_up(monkeypatch):
    c = _client()
    c._cmd_sock = MagicMock()
    cmds = []
    cleaned = []
    monkeypatch.setattr(c, "_command", lambda cmd: cmds.append(cmd) or {"ok": True})
    monkeypatch.setattr(c, "cleanup", lambda: cleaned.append(True))
    c.stop()
    assert cmds == [{"cmd": "stop"}]
    assert cleaned == [True]

    c2 = _client()
    c2._cmd_sock = MagicMock()
    cleaned2 = []
    monkeypatch.setattr(c2, "_command", lambda cmd: (_ for _ in ()).throw(RuntimeError("gone")))
    monkeypatch.setattr(c2, "cleanup", lambda: cleaned2.append(True))
    c2.stop()
    assert cleaned2 == [True]

    c3 = _client()
    cleaned3 = []
    monkeypatch.setattr(c3, "_command", lambda cmd: cmds.append(cmd))
    monkeypatch.setattr(c3, "cleanup", lambda: cleaned3.append(True))
    c3.stop()
    assert cleaned3 == [True]


def test_cleanup_closes_sockets_proc_and_removes_paths(monkeypatch):
    c = _client()
    cmd_sock = MagicMock()
    cmd_sock.close.side_effect = OSError("close failed")
    evt_sock = MagicMock()
    c._cmd_sock = cmd_sock
    c._evt_sock = evt_sock
    proc = MagicMock()
    proc.wait.side_effect = RuntimeError("wait failed")
    c._proc = proc
    c._cmd_sock_path = "/tmp/cmd.sock"
    c._evt_sock_path = "/tmp/evt.sock"
    c._tmp_dir = "/tmp/run-dir"
    unlinked = []
    monkeypatch.setattr(client_mod.os.path, "exists", lambda path: True)
    monkeypatch.setattr(client_mod.os, "unlink", lambda path: unlinked.append(path))
    monkeypatch.setattr(client_mod.os, "rmdir", lambda path: (_ for _ in ()).throw(OSError("not empty")))

    c.cleanup()
    assert c._cmd_sock is None and c._evt_sock is None
    assert c._proc is None
    assert proc.terminate.called
    assert proc.wait.called
    assert proc.kill.called
    assert unlinked == ["/tmp/cmd.sock", "/tmp/evt.sock"]


def test_cleanup_joins_reader_and_swallows_proc_terminate_errors(monkeypatch):
    c = _client()
    reader = MagicMock()
    reader.is_alive.return_value = True
    c._reader = reader
    proc = MagicMock()
    proc.terminate.side_effect = OSError("terminate failed")
    proc.wait.return_value = None
    c._proc = proc
    monkeypatch.setattr(client_mod.os.path, "exists", lambda path: False)
    c.cleanup()
    reader.join.assert_called_once_with(timeout=1.0)
    assert c._reader is None


def test_cleanup_skips_join_for_current_thread(monkeypatch):
    c = _client()
    reader = types.SimpleNamespace(is_alive=lambda: True, join=MagicMock())
    c._reader = reader
    monkeypatch.setattr(client_mod.threading, "current_thread", lambda: reader)
    c.cleanup()
    reader.join.assert_not_called()


def test_cleanup_swallows_unlink_error(monkeypatch):
    c = _client()
    c._cmd_sock_path = "/tmp/cmd.sock"
    monkeypatch.setattr(client_mod.os.path, "exists", lambda path: True)
    monkeypatch.setattr(client_mod.os, "unlink", lambda path: (_ for _ in ()).throw(OSError("locked")))
    c.cleanup()  # OSError is swallowed
    assert c._cmd_sock_path == "/tmp/cmd.sock"


def test_del_calls_cleanup_and_swallows_errors(monkeypatch):
    c = _client()
    called = []
    monkeypatch.setattr(c, "cleanup", lambda: called.append(True))
    c.__del__()
    assert called == [True]

    c2 = _client()
    monkeypatch.setattr(c2, "cleanup", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    c2.__del__()


# ── status cache / setters / read commands ────────────────────────────────────


def test_refresh_status_paths(monkeypatch):
    c = _client()
    assert c.refresh_status() is False

    c._proc = types.SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(
        c,
        "_command",
        lambda cmd: {"ok": True, "running": True, "port": 9999, "host": "h", "intercept": True, "scope": ["a"]},
    )
    assert c.refresh_status() is True
    assert c.port == 9999 and c.host == "h"
    assert c.intercept_enabled is True and c.scope == ["a"]

    c2 = _client()
    c2._proc = types.SimpleNamespace(poll=lambda: None)
    monkeypatch.setattr(c2, "_command", lambda cmd: (_ for _ in ()).throw(RuntimeError("down")))
    assert c2.refresh_status() is False


def test_apply_status_defaults_keep_existing_values():
    c = _client()
    c.port = 7777
    c.host = "keep.test"
    c.intercept_enabled = True
    c.scope = ["keep.test"]
    c._apply_status({})
    assert c.port == 7777
    assert c.host == "keep.test"
    assert c.intercept_enabled is True
    assert c.scope == ["keep.test"]
    assert c._running is False


def test_setters_offline_cache_state_without_ipc(monkeypatch):
    c = _client()
    c.set_intercept(True)
    c.set_scope(["a.test"])
    c.set_custom_headers({"X": "1"})
    c.set_enforce_scope(True)
    assert c.intercept_enabled is True
    assert c.scope == ["a.test"]
    assert c._custom_headers == {"X": "1"}
    assert c.enforce_scope is True

    c.set_custom_headers(None)
    assert c._custom_headers == {}


def test_setters_swallow_command_errors(monkeypatch):
    c = _with_sock()
    monkeypatch.setattr(c, "_command", lambda cmd: (_ for _ in ()).throw(RuntimeError("ipc failed")))
    c.set_intercept(True)
    c.set_scope(["a.test"])
    c.set_custom_headers({"X": "1"})
    c.set_enforce_scope(True)
    assert c.intercept_enabled is True
    assert c.scope == ["a.test"]
    assert c._custom_headers == {"X": "1"}
    assert c.enforce_scope is True


def test_getters_default_when_reply_lacks_fields(monkeypatch):
    c = _with_sock()
    monkeypatch.setattr(c, "_command", lambda cmd: {"ok": True})
    assert c.get_status() == {}
    assert c.get_requests() == []


def test_find_request_paths(monkeypatch):
    c = _with_sock()
    monkeypatch.setattr(c, "_command", lambda cmd: {"ok": True, "request": None})
    assert c.find_request("missing") is None

    monkeypatch.setattr(c, "_command", lambda cmd: {"ok": True, "request": _req_dict()})
    req = c.find_request("req-1")
    assert req is not None and req.id == "req-1" and req.method == "POST"

    monkeypatch.setattr(
        "pentool.utils.intercepted_request.InterceptedRequest.from_dict",
        lambda data: (_ for _ in ()).throw(ValueError("bad request")),
    )
    assert c.find_request("req-1") is None


def test_is_in_scope_online_and_offline_fallback(monkeypatch):
    c = _client()
    assert c.is_in_scope("a.test") is True
    c.set_scope(["only.test"])
    assert c.is_in_scope("a.test") is False
    assert c.is_in_scope("only.test") is True

    c2 = _with_sock()
    monkeypatch.setattr(c2, "_command", lambda cmd: {"ok": True, "in_scope": True})
    assert c2.is_in_scope("a.test") is True
    monkeypatch.setattr(c2, "_command", lambda cmd: {"ok": True, "in_scope": False})
    assert c2.is_in_scope("only.test") is False
    monkeypatch.setattr(c2, "_command", lambda cmd: {"ok": True, "in_scope": "not-bool"})
    c2.set_scope(["only.test"])
    assert c2.is_in_scope("only.test") is True
    assert c2.is_in_scope("other.test") is False

    c3 = _with_sock()
    monkeypatch.setattr(c3, "_command", lambda cmd: (_ for _ in ()).throw(RuntimeError("ipc failed")))
    assert c3.is_in_scope("anything.test") is True


def test_match_replace_rules_getter_and_setter(monkeypatch):
    class _Rule:
        def __init__(self, value):
            self.value = value

        def to_dict(self):
            return {"match": self.value}

    c = _client()
    assert c.match_replace_rules == []

    c2 = _with_sock()
    commands = []
    monkeypatch.setattr(c2, "_command", lambda cmd: commands.append(cmd) or {"ok": True, "rules": [{"m": 1}]})
    rules = c2.match_replace_rules
    assert rules == [{"m": 1}]
    assert commands == [{"cmd": "get_rules"}]

    sent = []
    monkeypatch.setattr(c2, "_command", lambda cmd: sent.append(cmd) or {"ok": True})
    c2.match_replace_rules = [_Rule("a"), {"m": "b"}, object()]
    assert sent == [{"cmd": "set_rules", "rules": [{"match": "a"}, {"m": "b"}]}]

    monkeypatch.setattr(c2, "_command", lambda cmd: (_ for _ in ()).throw(RuntimeError("ipc failed")))
    c2.match_replace_rules = [_Rule("a")]  # error swallowed
    assert c2.match_replace_rules == []


# ── transport details ─────────────────────────────────────────────────────────


def test_command_timeout_and_empty_chunk_return_ok():
    c = _client()
    sock = MagicMock()
    sock.recv.side_effect = socket.timeout()
    c._cmd_sock = sock
    assert c._command({"cmd": "stop"}) == {"ok": True}
    assert [call[0][0] for call in sock.settimeout.call_args_list] == [5.0, None]

    c2 = _client()
    sock2 = MagicMock()
    sock2.recv.return_value = b""
    c2._cmd_sock = sock2
    assert c2._command({"cmd": "stop"}) == {"ok": True}


def test_command_handles_multi_chunk_reply_and_settimeout_errors():
    c = _client()
    sock = MagicMock()
    sock.recv.side_effect = [b'{"ok":', b" true}\n"]
    sock.settimeout.side_effect = [None, OSError("timeout restore failed")]
    c._cmd_sock = sock
    assert c._command({"cmd": "status"}) == {"ok": True}


def test_command_dead_socket_reports_only_once(monkeypatch):
    c = _client()
    sock = MagicMock()
    sock.sendall.side_effect = BrokenPipeError(32, "Broken pipe")
    c._cmd_sock = sock
    c._proc = MagicMock()
    c._proc.poll.return_value = 1
    c._proc.stderr = None
    with pytest.raises(RuntimeError, match="proxy daemon closed the command socket"):
        c._command({"cmd": "start"})
    assert c._daemon_gone_reported is True
    with pytest.raises(RuntimeError):
        c._command({"cmd": "start"})


def test_collect_daemon_error_branches():
    c = _client()
    assert c._collect_daemon_error() is None

    c._proc = MagicMock()
    c._proc.poll.return_value = None
    assert c._collect_daemon_error() is None

    c._proc = MagicMock()
    c._proc.poll.return_value = 3
    c._proc.stderr = None
    assert c._collect_daemon_error() == "exit=3"

    c._proc = MagicMock()
    c._proc.poll.return_value = 4
    c._proc.stderr = io.BytesIO(b"stderr text\n")
    assert c._collect_daemon_error() == "exit=4, stderr: stderr text"

    c._proc = MagicMock()
    c._proc.poll.return_value = 5
    c._proc.stderr = types.SimpleNamespace(read=lambda n: (_ for _ in ()).throw(RuntimeError("read failed")))
    assert c._collect_daemon_error() == "failed to read daemon error: read failed"


def test_command_tolerant_behaviour():
    c = _client()
    assert c._command_tolerant({"cmd": "clear_requests"}) == {"ok": True}

    c2 = _with_sock()
    c2._command = lambda cmd: {"ok": True, "from": cmd["cmd"]}
    assert c2._command_tolerant({"cmd": "forward"}) == {"ok": True, "from": "forward"}

    c3 = _with_sock()
    c3._command = lambda cmd: (_ for _ in ()).throw(RuntimeError("ipc failed"))
    assert c3._command_tolerant({"cmd": "forward"}) == {"ok": True, "error": "proxy client not connected"}
