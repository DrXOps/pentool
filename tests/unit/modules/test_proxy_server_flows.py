"""Unit tests: modules/proxy.py — connection handling, HTTP/CONNECT flows, stop().

The transport boundary is faked: readers are real ``asyncio.StreamReader``
instances fed with bytes (or small doubles for error branches) and writers are
in-memory doubles, so no sockets are opened. ``_send_request`` is replaced
where the upstream HTTP client is not what is under test.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from pentool.core.event_bus import EventBus, override_event_bus
from pentool.core.events import ProxyRequestCaptured, ProxyRequestCompleted
from pentool.modules import proxy as proxy_module
from pentool.modules.match_replace import MatchReplaceRule
from pentool.modules.proxy import ProxyServer
from pentool.utils.parser import ParsedRequest, ParsedResponse


class _FakeWriter:
    """In-memory StreamWriter double: records writes, tracks close/drain calls."""

    def __init__(
        self,
        *,
        close_error: Exception | None = None,
        wait_error: Exception | None = None,
        wait_delay: float = 0.0,
    ) -> None:
        self.chunks: list[bytes] = []
        self.closed = False
        self.close_calls = 0
        self.drain_calls = 0
        self.wait_closed_calls = 0
        self.transport = MagicMock()
        self._close_error = close_error
        self._wait_error = wait_error
        self._wait_delay = wait_delay

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    async def drain(self) -> None:
        self.drain_calls += 1

    def close(self) -> None:
        self.close_calls += 1
        self.closed = True
        if self._close_error is not None:
            raise self._close_error

    async def wait_closed(self) -> None:
        self.wait_closed_calls += 1
        if self._wait_delay:
            await asyncio.sleep(self._wait_delay)
        if self._wait_error is not None:
            raise self._wait_error

    def data(self) -> bytes:
        return b"".join(self.chunks)


class _ChunkReader:
    """Minimal reader double returning scripted chunks, then EOF or an error."""

    def __init__(self, chunks: list[bytes], error: Exception | None = None) -> None:
        self._chunks = list(chunks)
        self._error = error

    async def read(self, _n: int = 4096) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        if self._error is not None:
            raise self._error
        return b""


class _IncompleteLineReader(_ChunkReader):
    """Reader whose ``readline`` raises ``IncompleteReadError`` after the scripted lines."""

    async def readline(self) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        raise asyncio.IncompleteReadError(b"", 1)


class _BlockingReader:
    """Reader that never returns data (for cancellation tests)."""

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate

    async def read(self, _n: int = 4096) -> bytes:
        await self._gate.wait()
        return b""


class _AsyncServer:
    """Async-context-manager double for ``asyncio.start_server`` results."""

    def __init__(self) -> None:
        self.served = False
        self.closed = False
        self.sockets = [MagicMock()]
        self.sockets[0].getsockname.return_value = ("127.0.0.1", 19081)

    async def __aenter__(self) -> "_AsyncServer":
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def serve_forever(self) -> None:
        self.served = True

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


class _RecordingBus(EventBus):
    """EventBus that records proxy events emitted by the code under test."""

    def __init__(self) -> None:
        super().__init__()
        self.captured: list[ProxyRequestCaptured] = []
        self.completed: list[ProxyRequestCompleted] = []
        self.subscribe(ProxyRequestCaptured, self.captured.append)
        self.subscribe(ProxyRequestCompleted, self.completed.append)


def _reader(data: bytes = b"") -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    if data:
        reader.feed_data(data)
    reader.feed_eof()
    return reader


def _server() -> ProxyServer:
    return ProxyServer(host="127.0.0.1", port=19081, cert_dir="unused-certs-dir")


class TestReadHttpMessage:
    @pytest.mark.asyncio
    async def test_reads_headers_and_content_length_body(self) -> None:
        raw = "POST /submit HTTP/1.1\r\nHost: example.com\r\nContent-Length: 5\r\n\r\nhello"
        message = await _server()._read_http_message(_reader(raw.encode()))
        assert message == raw

    @pytest.mark.asyncio
    async def test_empty_stream_returns_empty_string(self) -> None:
        assert await _server()._read_http_message(_reader()) == ""

    @pytest.mark.asyncio
    async def test_incomplete_body_is_not_included(self) -> None:
        raw = "POST /submit HTTP/1.1\r\nHost: example.com\r\nContent-Length: 10\r\n\r\nab"
        message = await _server()._read_http_message(_reader(raw.encode()))
        assert message.endswith("\r\n\r\n")
        assert "ab" not in message

    @pytest.mark.asyncio
    async def test_invalid_content_length_reads_headers_only(self) -> None:
        raw = "POST /submit HTTP/1.1\r\nHost: example.com\r\nContent-Length: abc\r\n\r\nbody"
        message = await _server()._read_http_message(_reader(raw.encode()))
        assert message.startswith("POST /submit HTTP/1.1")
        assert message.endswith("\r\n\r\n")
        assert "body" not in message

    @pytest.mark.asyncio
    async def test_incomplete_readline_returns_partial_or_empty(self) -> None:
        server = _server()
        empty = await server._read_http_message(_IncompleteLineReader([]))
        assert empty == ""
        partial = await server._read_http_message(_IncompleteLineReader([b"GET / HTTP/1.1\r\n"]))
        assert partial == "GET / HTTP/1.1\r\n"


class TestProcessConnection:
    @pytest.mark.asyncio
    async def test_http_request_is_dispatched_to_handle_http(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        called: dict[str, object] = {}

        async def fake_http(raw: str, reader: object, writer: object, is_https: bool = False) -> None:
            called["raw"] = raw
            called["is_https"] = is_https

        monkeypatch.setattr(server, "_handle_http", fake_http)
        raw = b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        await server._process_connection(_reader(raw), _FakeWriter())
        assert called["raw"] == raw.decode()
        assert called["is_https"] is False

    @pytest.mark.asyncio
    async def test_connect_request_is_dispatched_to_handle_connect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        called: dict[str, object] = {}

        async def fake_connect(raw: str, reader: object, writer: object) -> None:
            called["raw"] = raw

        monkeypatch.setattr(server, "_handle_connect", fake_connect)
        raw = b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n"
        await server._process_connection(_reader(raw), _FakeWriter())
        assert called["raw"] == raw.decode()

    @pytest.mark.asyncio
    async def test_empty_request_returns_without_dispatch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        calls: list[str] = []

        async def fake_http(*args: object, **kwargs: object) -> None:
            calls.append("http")

        async def fake_connect(*args: object, **kwargs: object) -> None:
            calls.append("connect")

        monkeypatch.setattr(server, "_handle_http", fake_http)
        monkeypatch.setattr(server, "_handle_connect", fake_connect)
        await server._process_connection(_reader(b"\r\n\r\n"), _FakeWriter())
        assert calls == []

    @pytest.mark.asyncio
    async def test_read_timeout_returns_quietly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "_READ_TIMEOUT", 0.01)
        writer = _FakeWriter()
        await server._process_connection(asyncio.StreamReader(), writer)
        assert writer.chunks == []
        assert server.requests == []


class TestHandleClient:
    @pytest.mark.asyncio
    async def test_connection_reset_is_swallowed_and_writer_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(server, "_process_connection", AsyncMock(side_effect=ConnectionResetError()))
        writer = _FakeWriter()
        await server._handle_client(_reader(), writer)
        assert writer.closed is True
        assert writer.wait_closed_calls == 1

    @pytest.mark.asyncio
    async def test_unexpected_error_is_swallowed_and_writer_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(server, "_process_connection", AsyncMock(side_effect=RuntimeError("boom")))
        writer = _FakeWriter()
        await server._handle_client(_reader(), writer)
        assert writer.closed is True

    @pytest.mark.asyncio
    async def test_wait_closed_timeout_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "_WRITER_CLOSE_GRACE", 0.01)
        monkeypatch.setattr(server, "_process_connection", AsyncMock(return_value=None))
        writer = _FakeWriter(wait_delay=1.0)
        await server._handle_client(_reader(), writer)
        assert writer.closed is True
        assert writer.wait_closed_calls == 1

    @pytest.mark.asyncio
    async def test_writer_close_os_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(server, "_process_connection", AsyncMock(return_value=None))
        writer = _FakeWriter(wait_error=OSError("reset"))
        await server._handle_client(_reader(), writer)
        assert writer.closed is True

    @pytest.mark.asyncio
    async def test_full_http_request_roundtrip_through_handle_client(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        response = ParsedResponse(status=200, reason="OK", headers={"Content-Type": "text/plain"}, body="pong")
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=response))
        raw = b"GET http://example.com/ping HTTP/1.1\r\nHost: example.com\r\n\r\n"
        writer = _FakeWriter()
        await server._handle_client(_reader(raw), writer)
        assert writer.closed is True
        assert writer.data().startswith(b"HTTP/1.1 200 OK\r\n")
        assert writer.data().endswith(b"pong")
        assert [r.url for r in server.requests] == ["http://example.com/ping"]


class TestHandleHttpFlows:
    @pytest.mark.asyncio
    async def test_invalid_request_returns_none_without_writing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        send = AsyncMock()
        monkeypatch.setattr(server, "_send_request", send)
        writer = _FakeWriter()
        result = await server._handle_http("GARBAGE", _reader(), writer)
        assert result is None
        assert writer.chunks == []
        send.assert_not_awaited()
        assert server.requests == []

    @pytest.mark.asyncio
    async def test_get_request_returns_response_and_emits_events(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        response = ParsedResponse(status=200, reason="OK", headers={"Content-Type": "text/plain"}, body="pong")
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=response))
        writer = _FakeWriter()
        bus = _RecordingBus()
        raw = "GET http://example.com/ping HTTP/1.1\r\nHost: example.com\r\n\r\n"
        with override_event_bus(bus):
            result = await server._handle_http(raw, _reader(), writer)
        assert result is response
        assert writer.data() == b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 4\r\n\r\npong"
        assert len(server.requests) == 1
        ireq = server.requests[0]
        assert (ireq.method, ireq.url, ireq.state) == ("GET", "http://example.com/ping", "forwarded")
        assert ireq.response is response
        assert [e.request_id for e in bus.captured] == [ireq.id]
        assert bus.captured[0].host == "example.com"
        assert bus.captured[0].method == "GET"
        assert [(e.request_id, e.status_code) for e in bus.completed] == [(ireq.id, 200)]

    @pytest.mark.asyncio
    async def test_out_of_scope_host_is_forwarded_direct_without_history(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.enforce_scope = True
        server.set_scope(["allowed.example.com"])
        response = ParsedResponse(status=200, reason="OK", headers={}, body="direct")
        send = AsyncMock(return_value=response)
        monkeypatch.setattr(server, "_send_request", send)
        writer = _FakeWriter()
        raw = "GET http://blocked.example.com/ HTTP/1.1\r\nHost: blocked.example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is response
        assert server.requests == []
        assert writer.data().endswith(b"direct")
        send.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_forward_direct_returns_none_when_upstream_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.enforce_scope = True
        server.set_scope(["allowed.example.com"])
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=None))
        writer = _FakeWriter()
        raw = "GET http://blocked.example.com/ HTTP/1.1\r\nHost: blocked.example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is None
        assert writer.chunks == []

    @pytest.mark.asyncio
    async def test_upstream_failure_sends_502_and_emits_status_zero(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=None))
        writer = _FakeWriter()
        bus = _RecordingBus()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        with override_event_bus(bus):
            result = await server._handle_http(raw, _reader(), writer)
        assert result is None
        assert writer.data() == b"HTTP/1.1 502 Bad Gateway\r\n\r\nProxy error"
        ireq = server.requests[0]
        assert ireq.state == "forwarded"
        assert ireq.response is None
        assert [(e.status_code, e.request_id) for e in bus.completed] == [(0, ireq.id)]

    @pytest.mark.asyncio
    async def test_match_replace_rewrites_request_body_before_sending(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.match_replace_rules = [MatchReplaceRule(id="r1", match="user=alice", replace="user=admin")]
        sent: dict[str, ParsedRequest] = {}

        async def fake_send(req: ParsedRequest) -> ParsedResponse:
            sent["req"] = req
            return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

        monkeypatch.setattr(server, "_send_request", fake_send)
        raw = "POST http://example.com/login HTTP/1.1\r\nHost: example.com\r\nContent-Length: 10\r\n\r\nuser=alice"
        await server._handle_http(raw, _reader(), _FakeWriter())
        assert sent["req"].body == "user=admin"
        assert sent["req"].url == "http://example.com/login"

    @pytest.mark.asyncio
    async def test_match_replace_unparsable_request_keeps_original(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.match_replace_rules = [
            MatchReplaceRule(id="r2", match="GET http://example.com/ HTTP/1.1", replace="BROKEN")
        ]
        sent: dict[str, ParsedRequest] = {}

        async def fake_send(req: ParsedRequest) -> ParsedResponse:
            sent["req"] = req
            return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

        monkeypatch.setattr(server, "_send_request", fake_send)
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        await server._handle_http(raw, _reader(), _FakeWriter())
        assert sent["req"].method == "GET"
        assert sent["req"].url == "http://example.com/"

    @pytest.mark.asyncio
    async def test_match_replace_rewrites_response_body(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.match_replace_rules = [
            MatchReplaceRule(id="r3", match="token=abc", replace="token=xyz", target="response")
        ]
        response = ParsedResponse(status=200, reason="OK", headers={}, body="token=abc")
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=response))
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is not None
        assert result.body == "token=xyz"
        assert writer.data().endswith(b"token=xyz")

    @pytest.mark.asyncio
    async def test_match_replace_unparsable_response_keeps_original(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.match_replace_rules = [
            MatchReplaceRule(id="r4", match="HTTP/1.1 200 OK", replace="BROKEN", target="response")
        ]
        response = ParsedResponse(status=200, reason="OK", headers={}, body="ok")
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=response))
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is response
        assert b"HTTP/1.1 200 OK" in writer.data()

    @pytest.mark.asyncio
    async def test_event_bus_failure_does_not_break_response(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        response = ParsedResponse(status=200, reason="OK", headers={}, body="ok")
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=response))

        class _BrokenBus:
            def emit(self, event: object) -> None:
                raise RuntimeError("bus down")

        monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: _BrokenBus())
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is response
        assert writer.data().endswith(b"ok")

    @pytest.mark.asyncio
    async def test_event_bus_failure_does_not_break_502(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(server, "_send_request", AsyncMock(return_value=None))

        class _BrokenBus:
            def emit(self, event: object) -> None:
                raise RuntimeError("bus down")

        monkeypatch.setattr("pentool.core.event_bus.get_event_bus", lambda: _BrokenBus())
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is None
        assert b"502 Bad Gateway" in writer.data()

    @pytest.mark.asyncio
    async def test_websocket_upgrade_delegates_to_handler(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        connect = AsyncMock(return_value=None)
        monkeypatch.setattr(server._ws_handler, "connect_and_handle", connect)
        send = AsyncMock()
        monkeypatch.setattr(server, "_send_request", send)
        raw = (
            "GET http://example.com/ws HTTP/1.1\r\nHost: example.com\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n\r\n"
        )
        writer = _FakeWriter()
        reader = _reader()
        result = await server._handle_http(raw, reader, writer)
        assert result is None
        assert server.requests[0].is_websocket is True
        connect.assert_awaited_once()
        kwargs = connect.await_args.kwargs
        assert kwargs["ireq"] is server.requests[0]
        assert kwargs["client_reader"] is reader
        assert kwargs["client_writer"] is writer
        send.assert_not_awaited()


class TestHandleHttpIntercept:
    @pytest.mark.asyncio
    async def test_intercepted_request_forwarded_unmodified(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.intercept_enabled = True
        response = ParsedResponse(status=200, reason="OK", headers={}, body="ok")
        send = AsyncMock(return_value=response)
        monkeypatch.setattr(server, "_send_request", send)
        writer = _FakeWriter()
        raw = "POST http://example.com/login HTTP/1.1\r\nHost: example.com\r\nContent-Length: 10\r\n\r\nuser=alice"
        task = asyncio.create_task(server._handle_http(raw, _reader(), writer))
        ireq = await asyncio.wait_for(server.intercept_queue.get(), timeout=2.0)
        assert ireq.state == "waiting"
        assert server.get_status()["waiting_count"] == 1
        server.forward(ireq.id)
        result = await asyncio.wait_for(task, timeout=2.0)
        assert result is response
        assert send.await_args.args[0].body == "user=alice"
        assert ireq.state == "forwarded"
        assert ireq._modified_raw is None

    @pytest.mark.asyncio
    async def test_intercepted_request_forwarded_with_modified_raw(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.intercept_enabled = True
        sent: dict[str, ParsedRequest] = {}

        async def fake_send(req: ParsedRequest) -> ParsedResponse:
            sent["req"] = req
            return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

        monkeypatch.setattr(server, "_send_request", fake_send)
        writer = _FakeWriter()
        raw = "POST http://example.com/login HTTP/1.1\r\nHost: example.com\r\nContent-Length: 10\r\n\r\nuser=alice"
        task = asyncio.create_task(server._handle_http(raw, _reader(), writer))
        ireq = await asyncio.wait_for(server.intercept_queue.get(), timeout=2.0)
        modified = (
            "POST http://example.com/login HTTP/1.1\r\nHost: example.com\r\nContent-Length: 17\r\n\r\nuser=admin&role=1"
        )
        server.forward(ireq.id, modified_raw=modified)
        result = await asyncio.wait_for(task, timeout=2.0)
        assert result is not None
        assert sent["req"].body == "user=admin&role=1"
        assert ireq.body == "user=admin&role=1"
        assert ireq._modified_raw == modified

    @pytest.mark.asyncio
    async def test_intercepted_invalid_modified_raw_keeps_original(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.intercept_enabled = True
        sent: dict[str, ParsedRequest] = {}

        async def fake_send(req: ParsedRequest) -> ParsedResponse:
            sent["req"] = req
            return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

        monkeypatch.setattr(server, "_send_request", fake_send)
        raw = "POST http://example.com/login HTTP/1.1\r\nHost: example.com\r\nContent-Length: 10\r\n\r\nuser=alice"
        task = asyncio.create_task(server._handle_http(raw, _reader(), _FakeWriter()))
        ireq = await asyncio.wait_for(server.intercept_queue.get(), timeout=2.0)
        server.forward(ireq.id, modified_raw="GARBAGE")
        result = await asyncio.wait_for(task, timeout=2.0)
        assert result is not None
        assert sent["req"].body == "user=alice"
        assert ireq.body == "user=alice"

    @pytest.mark.asyncio
    async def test_intercepted_request_dropped_sends_502(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.intercept_enabled = True
        send = AsyncMock(return_value=ParsedResponse(status=200, reason="OK", headers={}, body="ok"))
        monkeypatch.setattr(server, "_send_request", send)
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        task = asyncio.create_task(server._handle_http(raw, _reader(), writer))
        ireq = await asyncio.wait_for(server.intercept_queue.get(), timeout=2.0)
        server.drop(ireq.id)
        result = await asyncio.wait_for(task, timeout=2.0)
        assert result is None
        assert writer.data() == b"HTTP/1.1 502 Dropped by Proxy\r\n\r\n"
        assert ireq.state == "dropped"
        send.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_intercept_timeout_drops_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.intercept_enabled = True
        monkeypatch.setattr(proxy_module, "_INTERCEPT_TIMEOUT", 0.02)
        send = AsyncMock()
        monkeypatch.setattr(server, "_send_request", send)
        writer = _FakeWriter()
        raw = "GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"
        result = await server._handle_http(raw, _reader(), writer)
        assert result is None
        assert writer.data() == b"HTTP/1.1 502 Dropped by Proxy\r\n\r\n"
        assert server.requests[0].state == "dropped"
        send.assert_not_awaited()


class TestHandleConnect:
    @pytest.mark.asyncio
    async def test_malformed_connect_line_returns_without_writing(self) -> None:
        writer = _FakeWriter()
        await _server()._handle_connect("CONNECT\n", _reader(), writer)
        assert writer.chunks == []

    @pytest.mark.asyncio
    async def test_out_of_scope_connect_uses_raw_tunnel(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        server.enforce_scope = True
        server.set_scope(["allowed.example.com"])
        tunnel = AsyncMock()
        monkeypatch.setattr(server, "_tunnel_raw", tunnel)
        writer = _FakeWriter()
        reader = _reader()
        raw = "CONNECT blocked.example.com:443 HTTP/1.1\r\nHost: blocked.example.com:443\r\n\r\n"
        await server._handle_connect(raw, reader, writer)
        assert writer.data() == b"HTTP/1.1 200 Connection Established\r\n\r\n"
        tunnel.assert_awaited_once_with("blocked.example.com", "blocked.example.com:443", reader, writer)

    @pytest.mark.asyncio
    async def test_ssl_context_error_returns_after_200(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "create_ssl_context_for_domain", MagicMock(side_effect=ValueError("bad ca")))
        writer = _FakeWriter()
        await server._handle_connect("CONNECT example.com:443 HTTP/1.1\r\n\r\n", _reader(), writer)
        assert writer.data() == b"HTTP/1.1 200 Connection Established\r\n\r\n"

    @pytest.mark.asyncio
    async def test_tls_upgrade_error_returns_after_200(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "create_ssl_context_for_domain", MagicMock(return_value=MagicMock()))
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "start_tls", AsyncMock(side_effect=OSError("tls failed")))
        writer = _FakeWriter()
        await server._handle_connect("CONNECT example.com:443 HTTP/1.1\r\n\r\n", _reader(), writer)
        assert writer.data() == b"HTTP/1.1 200 Connection Established\r\n\r\n"

    @pytest.mark.asyncio
    async def test_tls_loop_rewrites_relative_requests_and_closes_transport(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "create_ssl_context_for_domain", MagicMock(return_value=MagicMock()))
        loop = asyncio.get_running_loop()
        tls_transport = MagicMock()
        monkeypatch.setattr(loop, "start_tls", AsyncMock(return_value=tls_transport))
        handled: list[tuple[str, bool]] = []

        async def fake_handle_http(raw_req: str, reader: object, writer: object, is_https: bool = False) -> object:
            handled.append((raw_req, is_https))
            return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

        monkeypatch.setattr(server, "_handle_http", fake_handle_http)
        monkeypatch.setattr(
            server,
            "_read_http_message",
            AsyncMock(
                side_effect=[
                    "GET https://example.com/absolute HTTP/1.1\r\nHost: example.com:443\r\n\r\n",
                    "GET /relative HTTP/1.1\r\nHost: example.com:443\r\n\r\n",
                    "",
                ]
            ),
        )
        await server._handle_connect("CONNECT example.com:443 HTTP/1.1\r\n\r\n", _reader(), _FakeWriter())
        assert len(handled) == 2
        assert handled[0][0].startswith("GET https://example.com/absolute HTTP/1.1")
        assert handled[1][0].startswith("GET https://example.com:443/relative HTTP/1.1")
        assert [is_https for _, is_https in handled] == [True, True]
        tls_transport.close.assert_called()

    @pytest.mark.asyncio
    async def test_tls_loop_stops_when_handle_http_returns_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "create_ssl_context_for_domain", MagicMock(return_value=MagicMock()))
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "start_tls", AsyncMock(return_value=MagicMock()))
        handle = AsyncMock(return_value=None)
        monkeypatch.setattr(server, "_handle_http", handle)
        monkeypatch.setattr(
            server,
            "_read_http_message",
            AsyncMock(side_effect=["GET /first HTTP/1.1\r\nHost: example.com:443\r\n\r\n", "GET /second HTTP/1.1"]),
        )
        await server._handle_connect("CONNECT example.com:443 HTTP/1.1\r\n\r\n", _reader(), _FakeWriter())
        handle.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_tls_loop_timeout_and_close_error_are_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "create_ssl_context_for_domain", MagicMock(return_value=MagicMock()))
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "start_tls", AsyncMock(return_value=MagicMock()))
        tls_writers: list[_FakeWriter] = []

        def _make_writer(*args: object, **kwargs: object) -> _FakeWriter:
            tls_writer = _FakeWriter(close_error=OSError("already closed"))
            tls_writers.append(tls_writer)
            return tls_writer

        monkeypatch.setattr(proxy_module.asyncio, "StreamWriter", _make_writer)
        monkeypatch.setattr(server, "_read_http_message", AsyncMock(side_effect=asyncio.TimeoutError()))
        await server._handle_connect("CONNECT example.com:443 HTTP/1.1\r\n\r\n", _reader(), _FakeWriter())
        assert len(tls_writers) == 1
        assert tls_writers[0].closed is True


class TestTunnelRaw:
    @pytest.mark.asyncio
    async def test_pipes_both_directions_and_closes_both_writers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rem_reader = _reader(b"server-data")
        rem_writer = _FakeWriter()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(rem_reader, rem_writer)))
        writer = _FakeWriter()
        await _server()._tunnel_raw("example.com", "example.com:8443", _reader(b"client-data"), writer)
        asyncio.open_connection.assert_awaited_once_with("example.com", 8443)
        assert rem_writer.data() == b"client-data"
        assert writer.data() == b"server-data"
        assert writer.closed is True
        assert rem_writer.closed is True
        assert writer.wait_closed_calls == 1
        assert rem_writer.wait_closed_calls == 1

    @pytest.mark.asyncio
    async def test_default_port_is_443(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_reader(), _FakeWriter())))
        await _server()._tunnel_raw("example.com", "example.com", _reader(), _FakeWriter())
        asyncio.open_connection.assert_awaited_once_with("example.com", 443)

    @pytest.mark.asyncio
    async def test_connect_failure_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(side_effect=OSError("refused")))
        writer = _FakeWriter()
        await _server()._tunnel_raw("example.com", "example.com:443", _reader(b"x"), writer)
        assert writer.chunks == []
        assert writer.closed is False

    @pytest.mark.asyncio
    async def test_pipe_errors_are_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rem_reader = _ChunkReader([], error=OSError("read failed"))
        rem_writer = _FakeWriter(close_error=OSError("close failed"), wait_error=asyncio.TimeoutError())
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(rem_reader, rem_writer)))
        writer = _FakeWriter(wait_error=asyncio.TimeoutError())
        client_reader = _ChunkReader([], error=ConnectionResetError())
        await _server()._tunnel_raw("example.com", "example.com:443", client_reader, writer)
        assert writer.closed is True
        assert rem_writer.closed is True

    @pytest.mark.asyncio
    async def test_pipe_cancellation_re_raises_and_closes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rem_writer = _FakeWriter()
        gate = asyncio.Event()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_BlockingReader(gate), rem_writer)))
        writer = _FakeWriter()
        task = asyncio.create_task(
            _server()._tunnel_raw("example.com", "example.com:443", _BlockingReader(gate), writer)
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.01)
        assert writer.closed is True
        assert rem_writer.closed is True


class TestStopBranches:
    @pytest.mark.asyncio
    async def test_stop_handles_server_timeout_and_http_client_error(self) -> None:
        server = _server()
        fake_server = MagicMock()
        fake_server.wait_closed = AsyncMock(side_effect=asyncio.TimeoutError)
        server._server = fake_server
        server._running = True
        client = MagicMock()
        client.close = AsyncMock(side_effect=OSError("close failed"))
        server._http_client = client
        await server.stop()
        fake_server.close.assert_called_once()
        assert server._server is None
        assert server._http_client is None
        assert server._running is False

    @pytest.mark.asyncio
    async def test_stop_cancels_pending_tasks(self) -> None:
        server = _server()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def worker() -> None:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        task = asyncio.create_task(worker())
        await started.wait()
        await server.stop()
        assert cancelled.is_set()
        assert task.cancelled()

    @pytest.mark.asyncio
    async def test_stop_drains_stubborn_task_and_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        monkeypatch.setattr(proxy_module, "_STOP_TASK_GRACE", 0.001)
        monkeypatch.setattr(proxy_module, "_STOP_TASK_DRAIN", 0.001)
        started = asyncio.Event()

        async def stubborn() -> None:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                # Survive the drain window: a second cancellation is swallowed too.
                for _ in range(2):
                    try:
                        await asyncio.sleep(0.2)
                    except asyncio.CancelledError:
                        continue
                return

        task = asyncio.create_task(stubborn())
        await started.wait()
        await server.stop()
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=2.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass
        assert task.done()


class TestServeForever:
    @pytest.mark.asyncio
    async def test_serve_forever_starts_and_serves(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        fake_server = _AsyncServer()
        monkeypatch.setattr(proxy_module, "load_or_create_ca", lambda cert_dir: ("ca.crt", "ca.key"))
        monkeypatch.setattr(asyncio, "start_server", AsyncMock(return_value=fake_server))
        await server.serve_forever()
        assert fake_server.served is True
        assert server.is_running is True


class TestThreadsafeSettersAndDelegates:
    @pytest.mark.asyncio
    async def test_set_event_threadsafe_uses_running_loop(self) -> None:
        server = _server()
        server._loop = asyncio.get_running_loop()
        event = asyncio.Event()
        server._set_event_threadsafe(event)
        await asyncio.sleep(0)
        assert event.is_set()

    def test_set_event_threadsafe_fallback_survives_event_error(self) -> None:
        server = _server()
        server._loop = None

        class _BrokenEvent:
            def __init__(self) -> None:
                self.attempts = 0

            def set(self) -> None:
                self.attempts += 1
                raise RuntimeError("event loop closed")

        event = _BrokenEvent()
        server._set_event_threadsafe(event)
        assert event.attempts == 1

    @pytest.mark.asyncio
    async def test_set_intercept_with_running_loop(self) -> None:
        server = _server()
        server._loop = asyncio.get_running_loop()
        server.set_intercept(True)
        await asyncio.sleep(0)
        assert server.intercept_enabled is True

    def test_set_intercept_without_loop_sets_directly(self) -> None:
        server = _server()
        server._loop = None
        server.set_intercept(True)
        assert server.intercept_enabled is True

    @pytest.mark.asyncio
    async def test_ws_tunnel_delegates_to_handler(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        tunnel = AsyncMock()
        monkeypatch.setattr(server._ws_handler, "tunnel", tunnel)
        cr, cw, sr, sw = _reader(), _FakeWriter(), _reader(), _FakeWriter()
        await server._ws_tunnel("rid", cr, cw, sr, sw)
        tunnel.assert_awaited_once_with(
            request_id="rid",
            client_reader=cr,
            client_writer=cw,
            srv_reader=sr,
            srv_writer=sw,
        )


class TestResponseToBytesBranches:
    def test_raw_body_bytes_and_kept_header(self) -> None:
        resp = ParsedResponse(
            status=200,
            reason="OK",
            headers={"Content-Type": "application/octet-stream", "Content-Length": "99"},
            body="ignored",
            _raw_body=b"\x00\x01\x02",
        )
        out = _server()._response_to_bytes(resp)
        assert (
            out == b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 3\r\n\r\n\x00\x01\x02"
        )

    def test_empty_body_sets_zero_content_length(self) -> None:
        resp = ParsedResponse(status=204, reason="No Content", headers={}, body="")
        out = _server()._response_to_bytes(resp)
        assert out == b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n"


class TestSendRequest:
    @pytest.mark.asyncio
    async def test_send_request_uses_cached_client(self) -> None:
        server = _server()
        response = ParsedResponse(status=200, reason="OK", headers={}, body="ok")
        client = MagicMock()
        client.send = AsyncMock(return_value=response)
        server._http_client = client
        req = ParsedRequest(method="GET", url="http://example.com/", headers={"Host": "example.com"})
        result = await server._send_request(req)
        assert result is response
        client.send.assert_awaited_once_with(req)

    @pytest.mark.asyncio
    async def test_send_request_creates_shared_client_when_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        server = _server()
        response = ParsedResponse(status=200, reason="OK", headers={}, body="ok")
        client = MagicMock()
        client.send = AsyncMock(return_value=response)
        monkeypatch.setattr("pentool.utils.http_client.get_shared_http_client", lambda **kw: client)
        monkeypatch.setattr("pentool.core.config.get_config", lambda: MagicMock())
        req = ParsedRequest(method="GET", url="http://example.com/", headers={"Host": "example.com"})
        result = await server._send_request(req)
        assert result is response
        assert server._http_client is client
        assert client.send.await_args.args[0] is req

    @pytest.mark.asyncio
    async def test_send_request_network_error_returns_none(self) -> None:
        server = _server()
        client = MagicMock()
        client.send = AsyncMock(side_effect=aiohttp.ClientError("boom"))
        server._http_client = client
        req = ParsedRequest(method="GET", url="http://example.com/", headers={"Host": "example.com"})
        assert await server._send_request(req) is None
