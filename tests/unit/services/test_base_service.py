"""Unit tests for pentool/services/base_service.py."""

from __future__ import annotations

import asyncio
from unittest.mock import Mock, patch

import pytest

from pentool.core.event_bus import EventBus
from pentool.services.base_service import BaseService


class TestBaseServiceInit:
    """Test BaseService initialization."""

    def test_init_with_defaults(self):
        """Initialize with default singleton EventBus."""
        service = BaseService()

        assert service._bus is not None
        assert service._tui_loop is None
        assert service._on_log is None

    def test_init_with_custom_event_bus(self):
        """Initialize with custom EventBus."""
        custom_bus = EventBus()
        service = BaseService(event_bus=custom_bus)

        assert service._bus is custom_bus

    def test_init_with_tui_loop(self):
        """Initialize with TUI event loop."""
        loop = asyncio.new_event_loop()
        service = BaseService(tui_loop=loop)

        assert service._tui_loop is loop
        loop.close()

    def test_init_with_on_log_callback(self):
        """Initialize with log callback."""
        callback = Mock()
        service = BaseService(on_log=callback)

        assert service._on_log is callback


class TestBaseServiceEmit:
    """Test _emit method."""

    def test_emit_without_tui_loop(self):
        """Emit delivers the event synchronously to bus subscribers."""
        bus = EventBus()
        service = BaseService(event_bus=bus)

        from pentool.core.events import ScanStarted

        event = ScanStarted(targets=["http://example.com"], checks=[], source="test")
        received = []
        bus.subscribe(ScanStarted, received.append)

        service._emit(event)

        assert received == [event]

    @pytest.mark.asyncio
    async def test_emit_with_tui_loop(self):
        """Emit schedules delivery on the TUI loop via emit_threadsafe."""
        bus = EventBus()
        loop = asyncio.get_running_loop()
        service = BaseService(event_bus=bus, tui_loop=loop)

        from pentool.core.events import ScanStarted

        event = ScanStarted(targets=["http://example.com"], checks=[], source="test")
        received = []
        bus.subscribe(ScanStarted, received.append)

        service._emit(event)

        # Thread-safe path: not delivered inline, scheduled on the loop.
        assert received == []
        await asyncio.sleep(0.01)
        assert received == [event]

    def test_emit_with_closed_loop_falls_back(self):
        """Emit falls back to direct emit if tui_loop is closed."""
        bus = EventBus()
        loop = asyncio.new_event_loop()

        service = BaseService(event_bus=bus, tui_loop=loop)

        # Close loop after service creation
        loop.close()

        from pentool.core.events import ScanStarted

        event = ScanStarted(targets=["http://example.com"], checks=[], source="test")
        received = []
        bus.subscribe(ScanStarted, received.append)

        service._emit(event)

        assert received == [event], "closed tui_loop must fall back to a direct emit"

    def test_emit_handles_exception_gracefully(self):
        """Emit swallows bus exceptions and keeps working afterwards."""
        bus = EventBus()
        service = BaseService(event_bus=bus)

        from pentool.core.events import ScanStarted

        event = ScanStarted(targets=["http://example.com"], checks=[], source="test")
        attempted = []

        def raise_error(evt):
            attempted.append(evt)
            raise RuntimeError("Test error")

        original_emit = bus.emit
        bus.emit = raise_error
        try:
            service._emit(event)  # must not raise
        finally:
            bus.emit = original_emit

        assert attempted == [event], "the failing emit was attempted once"

        # The service stays usable after a failing emit.
        received = []
        bus.subscribe(ScanStarted, received.append)
        service._emit(event)
        assert received == [event]


class TestBaseServiceLog:
    """Test _log method."""

    def test_log_with_callback(self):
        """Log calls callback when set."""
        logs = []

        def capture_log(msg):
            logs.append(msg)

        service = BaseService(on_log=capture_log)

        service._log("[cyan]TEST[/cyan] message")

        assert len(logs) == 1
        assert logs[0] == "[cyan]TEST[/cyan] message"

    def test_log_without_callback(self):
        """Log is a silent no-op when no callback is set."""
        service = BaseService()

        with patch("pentool.services.base_service.logger") as mock_logger:
            service._log("test message")

        assert service._on_log is None
        mock_logger.debug.assert_not_called()
        mock_logger.info.assert_not_called()
        mock_logger.warning.assert_not_called()

    def test_log_handles_callback_exception(self):
        """Log swallows callback exceptions and records them at debug level."""
        seen = []

        def raise_error(msg):
            seen.append(msg)
            raise RuntimeError("Test error")

        service = BaseService(on_log=raise_error)

        with patch("pentool.services.base_service.logger") as mock_logger:
            service._log("test message")

        assert seen == ["test message"], "callback was invoked once with the message"
        assert mock_logger.debug.call_count == 1, "callback failure must be logged, not propagated"

    def test_log_multiple_messages(self):
        """Log handles multiple messages."""
        logs = []

        def capture_log(msg):
            logs.append(msg)

        service = BaseService(on_log=capture_log)

        service._log("message 1")
        service._log("message 2")
        service._log("message 3")

        assert len(logs) == 3
        assert logs == ["message 1", "message 2", "message 3"]


class TestBaseServiceIntegration:
    """Test BaseService in integration scenarios."""

    @pytest.mark.asyncio
    async def test_emit_and_log_together(self):
        """Test emit and log work together."""
        bus = EventBus()
        logs = []

        def capture_log(msg):
            logs.append(msg)

        service = BaseService(event_bus=bus, on_log=capture_log)

        from pentool.core.events import ScanStarted

        event = ScanStarted(targets=["http://example.com"], checks=[], source="test")

        service._emit(event)
        service._log("[info]Request completed")

        await asyncio.sleep(0.01)

        # At least log should work
        assert len(logs) == 1

    def test_subclass_can_use_base_methods(self):
        """Subclasses can use _emit and _log directly."""

        class MyService(BaseService):
            def do_work(self):
                self._log("Starting work")
                from pentool.core.events import ScanStarted

                self._emit(ScanStarted(targets=["http://example.com"], checks=[], source="test"))

        logs = []

        bus = EventBus()

        service = MyService(event_bus=bus, on_log=lambda m: logs.append(m))
        service.do_work()

        # At least log should work
        assert len(logs) == 1
