"""Unit tests: modules/websocket_handler.py — tunnel relays and connect_and_handle.

The transport boundary is faked: readers are real ``asyncio.StreamReader``
instances fed with frame bytes (or small doubles for error branches), writers
are in-memory doubles, and ``asyncio.open_connection`` is replaced, so no
sockets are opened.
"""

from __future__ import annotations

import asyncio
import ssl
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from pentool.core.event_bus import EventBus, override_event_bus
from pentool.core.events import ProxyRequestCompleted, WebSocketFrameEvent
from pentool.modules import websocket_handler as ws_module
from pentool.modules.websocket_handler import WebSocketHandler
from pentool.utils.intercepted_request import InterceptedRequest
from pentool.utils.parser import ParsedRequest

_UPGRADE_101 = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"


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


class _BlockingReader:
    """Reader that never returns data (for cancellation tests)."""

    def __init__(self, gate: asyncio.Event) -> None:
        self._gate = gate

    async def read(self, _n: int = 4096) -> bytes:
        await self._gate.wait()
        return b""


class _RecordingBus(EventBus):
    """EventBus that records WebSocket frames and completed proxy requests."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: list[WebSocketFrameEvent] = []
        self.completed: list[ProxyRequestCompleted] = []
        self.subscribe(WebSocketFrameEvent, self.frames.append)
        self.subscribe(ProxyRequestCompleted, self.completed.append)


def _feed(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    if data:
        reader.feed_data(data)
    reader.feed_eof()
    return reader


def _ws_request(url: str = "ws://example.com/chat", headers: dict[str, str] | None = None) -> ParsedRequest:
    base_headers = {"Host": "example.com", "Upgrade": "websocket", "Connection": "Upgrade"}
    if headers:
        base_headers.update(headers)
    return ParsedRequest(method="GET", url=url, headers=base_headers, body="")


def _intercepted(url: str = "ws://example.com/chat", *, is_https: bool = False) -> InterceptedRequest:
    return InterceptedRequest(
        id="ws-req-1",
        method="GET",
        url=url,
        headers={},
        body="",
        timestamp=datetime.now(timezone.utc),
        is_https=is_https,
    )


class TestTunnel:
    @pytest.mark.asyncio
    async def test_relays_frames_both_ways_and_emits_events(self) -> None:
        handler = WebSocketHandler()
        text = WebSocketHandler.build_frame(0x1, b"hello")
        binary = WebSocketHandler.build_frame(0x2, b"\x00\x01")
        ping = WebSocketHandler.build_frame(0x9, b"p")
        close = WebSocketHandler.build_frame(0x8, b"")
        client_bytes = text + binary + ping + close
        server_bytes = WebSocketHandler.build_frame(0x1, b"reply")
        client_writer, srv_writer = _FakeWriter(), _FakeWriter()
        bus = _RecordingBus()
        with override_event_bus(bus):
            await handler.tunnel("rid-1", _feed(client_bytes), client_writer, _feed(server_bytes), srv_writer)
        assert srv_writer.data() == client_bytes
        assert client_writer.data() == server_bytes
        assert client_writer.closed is True
        assert srv_writer.closed is True
        assert client_writer.wait_closed_calls == 1
        assert srv_writer.wait_closed_calls == 1
        c2s = [(e.opcode, e.payload, e.payload_text) for e in bus.frames if e.direction == "client->server"]
        s2c = [(e.opcode, e.payload, e.payload_text) for e in bus.frames if e.direction == "server->client"]
        assert c2s == [(0x1, b"hello", "hello"), (0x2, b"\x00\x01", ""), (0x8, b"", "")]
        assert s2c == [(0x1, b"reply", "reply")]
        assert all(e.request_id == "rid-1" and e.source == "proxy" for e in bus.frames)

    @pytest.mark.asyncio
    async def test_frame_split_across_chunks_is_reassembled(self) -> None:
        handler = WebSocketHandler()
        frame = WebSocketHandler.build_frame(0x1, b"split-payload")
        client_writer, srv_writer = _FakeWriter(), _FakeWriter()
        bus = _RecordingBus()
        with override_event_bus(bus):
            await handler.tunnel(
                "rid-2",
                _ChunkReader([frame[:2], frame[2:]]),
                client_writer,
                _ChunkReader([]),
                srv_writer,
            )
        assert srv_writer.data() == frame
        assert [e.payload_text for e in bus.frames] == ["split-payload"]

    @pytest.mark.asyncio
    async def test_emit_error_does_not_stop_relay(self) -> None:
        handler = WebSocketHandler()
        frame = WebSocketHandler.build_frame(0x1, b"payload")

        class _BrokenBus:
            def emit(self, event: object) -> None:
                raise RuntimeError("bus down")

        srv_writer = _FakeWriter()
        with override_event_bus(_BrokenBus()):
            await handler.tunnel("rid-3", _feed(frame), _FakeWriter(), _feed(b""), srv_writer)
        assert srv_writer.data() == frame
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_connection_errors_are_swallowed_and_writers_closed(self) -> None:
        handler = WebSocketHandler()

        class _BrokenWriter(_FakeWriter):
            def write(self, data: bytes) -> None:
                raise BrokenPipeError()

        client_writer = _BrokenWriter()
        srv_writer = _FakeWriter()
        client_reader = _ChunkReader([], error=ConnectionResetError())
        srv_reader = _ChunkReader([WebSocketHandler.build_frame(0x1, b"late")])
        with override_event_bus(EventBus()):
            await handler.tunnel("rid-4", client_reader, client_writer, srv_reader, srv_writer)
        assert client_writer.closed is True
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_generic_relay_error_and_close_error_are_swallowed(self) -> None:
        handler = WebSocketHandler()
        client_writer = _FakeWriter(close_error=RuntimeError("close failed"))
        srv_writer = _FakeWriter()
        client_reader = _ChunkReader([], error=ValueError("read failed"))
        with override_event_bus(EventBus()):
            await handler.tunnel("rid-5", client_reader, client_writer, _ChunkReader([]), srv_writer)
        assert client_writer.closed is True
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_cancellation_closes_writers_and_reraises(self) -> None:
        handler = WebSocketHandler()
        gate = asyncio.Event()
        client_writer = _FakeWriter(close_error=RuntimeError("close failed"))
        srv_writer = _FakeWriter()
        task = asyncio.create_task(
            handler.tunnel("rid-6", _BlockingReader(gate), client_writer, _BlockingReader(gate), srv_writer)
        )
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Let the cancelled relay tasks run their except/finally blocks.
        await asyncio.sleep(0.01)
        assert client_writer.closed is True
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_missing_event_bus_module_still_relays(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        frame = WebSocketHandler.build_frame(0x1, b"no-bus")
        srv_writer = _FakeWriter()
        monkeypatch.setitem(sys.modules, "pentool.core.event_bus", None)
        await handler.tunnel("rid-8", _feed(frame), _FakeWriter(), _feed(b""), srv_writer)
        assert srv_writer.data() == frame
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_tunnel_close_grace_timeout_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(ws_module, "_WRITER_CLOSE_GRACE", 0.01)
        client_writer = _FakeWriter(wait_delay=1.0)
        srv_writer = _FakeWriter(close_error=RuntimeError("close failed"))
        with override_event_bus(EventBus()):
            await handler.tunnel("rid-7", _ChunkReader([]), client_writer, _ChunkReader([]), srv_writer)
        assert client_writer.closed is True
        assert srv_writer.closed is True
        assert client_writer.wait_closed_calls == 1


class TestConnectAndHandle:
    @pytest.mark.asyncio
    async def test_plain_ws_101_upgrades_and_delegates_to_tunnel(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        srv_reader = _feed(_UPGRADE_101)
        srv_writer, client_writer = _FakeWriter(), _FakeWriter()
        open_conn = AsyncMock(return_value=(srv_reader, srv_writer))
        monkeypatch.setattr(asyncio, "open_connection", open_conn)
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        ireq = _intercepted()
        bus = _RecordingBus()
        with override_event_bus(bus):
            await handler.connect_and_handle(_ws_request(), ireq, _feed(b""), client_writer)
        open_conn.assert_awaited_once_with("example.com", 80)
        assert srv_writer.data().startswith(b"GET /chat HTTP/1.1\r\n")
        assert b"Upgrade: websocket" in srv_writer.data()
        assert client_writer.data() == _UPGRADE_101
        assert ireq.state == "forwarded"
        assert ireq.response is not None
        assert ireq.response.status == 101
        assert [(e.request_id, e.status_code) for e in bus.completed] == [("ws-req-1", 101)]
        tunnel.assert_awaited_once()
        kwargs = tunnel.await_args.kwargs
        assert kwargs["request_id"] == "ws-req-1"
        assert kwargs["srv_reader"] is srv_reader
        assert kwargs["srv_writer"] is srv_writer
        assert kwargs["client_writer"] is client_writer

    @pytest.mark.asyncio
    async def test_wss_uses_cached_ssl_context(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(ws_module, "_SSL_CTX", None)
        fake_ctx = MagicMock()
        create_ctx = MagicMock(return_value=fake_ctx)
        monkeypatch.setattr(ssl, "create_default_context", create_ctx)
        open_conn = AsyncMock(side_effect=[(_feed(_UPGRADE_101), _FakeWriter()), (_feed(_UPGRADE_101), _FakeWriter())])
        monkeypatch.setattr(asyncio, "open_connection", open_conn)
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        req = _ws_request("wss://secure.example.com:8443/ws", {"Host": "secure.example.com:8443"})
        ireq = _intercepted("wss://secure.example.com:8443/ws")
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(req, ireq, _feed(b""), _FakeWriter())
            await handler.connect_and_handle(
                req, _intercepted("wss://secure.example.com:8443/ws"), _feed(b""), _FakeWriter()
            )
        assert create_ctx.call_count == 1
        assert ws_module._SSL_CTX is fake_ctx
        assert fake_ctx.check_hostname is False
        assert fake_ctx.verify_mode == ssl.CERT_NONE
        assert open_conn.await_args_list[0].args == ("secure.example.com", 8443)
        assert open_conn.await_args_list[0].kwargs == {"ssl": fake_ctx}
        assert open_conn.await_args_list[1].kwargs == {"ssl": fake_ctx}

    @pytest.mark.asyncio
    async def test_https_flag_forces_ssl_and_default_port_443(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(ws_module, "_SSL_CTX", None)
        fake_ctx = MagicMock()
        monkeypatch.setattr(ssl, "create_default_context", MagicMock(return_value=fake_ctx))
        open_conn = AsyncMock(return_value=(_feed(_UPGRADE_101), _FakeWriter()))
        monkeypatch.setattr(asyncio, "open_connection", open_conn)
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        ireq = _intercepted("ws://example.com/ws", is_https=True)
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(_ws_request("ws://example.com/ws"), ireq, _feed(b""), _FakeWriter())
        assert open_conn.await_args.args == ("example.com", 443)
        assert open_conn.await_args.kwargs == {"ssl": fake_ctx}

    @pytest.mark.asyncio
    async def test_host_falls_back_to_host_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        open_conn = AsyncMock(return_value=(_feed(_UPGRADE_101), _FakeWriter()))
        monkeypatch.setattr(asyncio, "open_connection", open_conn)
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        req = ParsedRequest(
            method="GET",
            url="",
            headers={"Host": "fallback.example.com:9000", "Upgrade": "websocket"},
            body="",
        )
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(req, _intercepted(""), _feed(b""), _FakeWriter())
        open_conn.assert_awaited_once_with("fallback.example.com", 80)

    @pytest.mark.asyncio
    async def test_non_101_response_is_forwarded_and_tunnel_skipped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        raw = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"
        srv_writer = _FakeWriter(wait_error=asyncio.TimeoutError())
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(raw), srv_writer)))
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        client_writer = _FakeWriter()
        ireq = _intercepted()
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(_ws_request(), ireq, _feed(b""), client_writer)
        assert client_writer.data() == raw
        assert srv_writer.closed is True
        assert srv_writer.wait_closed_calls == 1
        tunnel.assert_not_awaited()
        assert ireq.state == "waiting"
        assert ireq.response is None

    @pytest.mark.asyncio
    async def test_response_without_status_code_is_treated_as_non_101(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        raw = b"GARBAGE\r\n\r\n"
        srv_writer = _FakeWriter()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(raw), srv_writer)))
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        client_writer = _FakeWriter()
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), client_writer)
        assert client_writer.data() == raw
        tunnel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_response_parse_error_is_swallowed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(_UPGRADE_101), _FakeWriter())))
        monkeypatch.setattr("pentool.utils.parser.parse_http_response", MagicMock(side_effect=ValueError("bad")))
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)
        ireq = _intercepted()
        with override_event_bus(EventBus()):
            await handler.connect_and_handle(_ws_request(), ireq, _feed(b""), _FakeWriter())
        assert ireq.response is None
        assert ireq.state == "forwarded"
        tunnel.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_event_bus_failure_does_not_break_upgrade(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(_UPGRADE_101), _FakeWriter())))
        tunnel = AsyncMock()
        monkeypatch.setattr(handler, "tunnel", tunnel)

        class _BrokenBus:
            def emit(self, event: object) -> None:
                raise RuntimeError("bus down")

        client_writer = _FakeWriter()
        with override_event_bus(_BrokenBus()):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), client_writer)
        assert client_writer.data().startswith(b"HTTP/1.1 101")
        tunnel.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cancelled_during_open_closes_client_writer_and_reraises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(side_effect=asyncio.CancelledError()))
        client_writer = _FakeWriter(wait_error=OSError("reset"))
        with pytest.raises(asyncio.CancelledError):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), client_writer)
        assert client_writer.closed is True
        assert client_writer.wait_closed_calls == 1

    @pytest.mark.asyncio
    async def test_cancelled_in_tunnel_closes_both_writers_and_reraises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        srv_writer = _FakeWriter()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(_UPGRADE_101), srv_writer)))
        monkeypatch.setattr(handler, "tunnel", AsyncMock(side_effect=asyncio.CancelledError()))
        client_writer = _FakeWriter()
        with override_event_bus(EventBus()), pytest.raises(asyncio.CancelledError):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), client_writer)
        assert client_writer.closed is True
        assert srv_writer.closed is True
        assert client_writer.wait_closed_calls == 1
        assert srv_writer.wait_closed_calls == 1

    @pytest.mark.asyncio
    async def test_exception_in_tunnel_closes_srv_writer_and_reraises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        srv_writer = _FakeWriter(close_error=RuntimeError("close failed"))
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(return_value=(_feed(_UPGRADE_101), srv_writer)))
        monkeypatch.setattr(handler, "tunnel", AsyncMock(side_effect=RuntimeError("tunnel failed")))
        with override_event_bus(EventBus()), pytest.raises(RuntimeError, match="tunnel failed"):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), _FakeWriter())
        assert srv_writer.closed is True

    @pytest.mark.asyncio
    async def test_open_connection_error_is_reraised(self, monkeypatch: pytest.MonkeyPatch) -> None:
        handler = WebSocketHandler()
        monkeypatch.setattr(asyncio, "open_connection", AsyncMock(side_effect=OSError("connection refused")))
        with pytest.raises(OSError, match="connection refused"):
            await handler.connect_and_handle(_ws_request(), _intercepted(), _feed(b""), _FakeWriter())
