"""Unit tests for NotificationsMixin (Stage 5.1)."""

from __future__ import annotations

import types
from unittest.mock import patch

import pytest
from textual.css.query import NoMatches

from pentool.tui.mixins.notifications import NotificationsMixin


class _FakeBase:
    """Provides the `notify` the mixin calls via super()."""

    def __init__(self):
        self.super_notified = []

    def notify(self, message, **kwargs):
        self.super_notified.append((message, kwargs))


class _FakeApp(NotificationsMixin, _FakeBase):
    def __init__(self):
        super().__init__()
        self._cfg = types.SimpleNamespace(notifications_sound_enabled=False)
        self.timers = []

    def set_timer(self, delay, callback):
        self.timers.append((delay, callback))

    def query_one(self, selector, cls=None):
        # The module-tabs row is not in the tree — exactly `NoMatches` (ADR-6 clause 4):
        # `flash()` is designed for this, while `Exception` would hide a typo.
        raise NoMatches()

    def _refresh_notifications(self):
        # Textual App provides this; fake exposes a no-op for the scheduled cb.
        return None


class TestNotificationsMixin:
    def test_notify_delegates_to_super(self):
        app = _FakeApp()
        app.notify("hello", severity="success", timeout=2.0)
        assert app.super_notified, "did not call super().notify"
        msg, kwargs = app.super_notified[0]
        assert msg == "hello"
        assert kwargs["severity"] == "success"
        assert kwargs["timeout"] == 2.0

    def test_notify_schedules_refresh(self):
        app = _FakeApp()
        app.notify("with timeout", timeout=3.0)
        # scheduled a refresh ~ timeout+0.5
        assert app.timers, "expected a _refresh_notifications timer"
        delay, cb = app.timers[0]
        assert delay == pytest.approx(3.5)

    def test_flash_swallows_unmounted(self):
        app = _FakeApp()
        queried: list[str] = []

        def _query_one(selector, cls=None):
            queried.append(selector)
            raise NoMatches()

        app.query_one = _query_one
        with patch("pentool.tui.mixins.notifications.logger") as mock_logger:
            app.flash("x")

        # flash addressed the module-tabs widget, then logged the missing widget
        # instead of raising: the message is dropped, not crashed on.
        assert queried == ["#module-tabs"], "flash did not look up the module-tabs widget"
        mock_logger.debug.assert_called_once()
        log_args = mock_logger.debug.call_args.args
        assert "module tabs unavailable" in log_args[0]
        assert isinstance(log_args[1], NoMatches), "the swallowed error is logged for diagnosis"

    # ── "failed notification" regression guards ──────────────────────────────
    # notify() is called from many contexts (proxy threads, timers, near
    # teardown). It must NEVER raise — a raised notify surfaces to the user as
    # an error toast / "failed notification" and can take down the action that
    # triggered it.

    def test_notify_does_not_raise_when_set_timer_missing(self):
        """Host without set_timer (e.g. non-App, or winding down) -> toast shown, timer failure logged."""
        app = _FakeApp()
        app.set_timer = None  # type: ignore[assignment]
        with patch("pentool.tui.mixins.notifications.logger") as mock_logger:
            app.notify("x", timeout=2.0)

        # The toast itself still reaches Textual; only the refresh timer fails.
        assert app.super_notified == [
            ("x", {"title": "", "severity": "information", "timeout": 2.0, "markup": False})
        ]
        assert app.timers == [], "no refresh timer can be scheduled without set_timer"
        mock_logger.debug.assert_called_once()
        log_args = mock_logger.debug.call_args.args
        assert "could not schedule toast refresh timer" in log_args[0]
        assert isinstance(log_args[1], TypeError), "the swallowed timer failure is logged"

    def test_notify_does_not_raise_when_refresh_missing(self):
        """Host without _refresh_notifications -> timer scheduling skipped, no raise."""

        # A host that does NOT define _refresh_notifications (e.g. a non-App
        # object, or a class that dropped it). notify must not blow up.
        class _NoRefresh(_FakeApp):
            _refresh_notifications = None  # unavailable

        app = _NoRefresh()
        app.notify("x", timeout=2.0)  # should not raise
        assert app.super_notified, "super().notify still called"

    def test_notify_does_not_raise_when_sound_missing(self):
        """_cfg without notifications_sound_enabled -> sound branch skipped."""
        app = _FakeApp()
        app._cfg = types.SimpleNamespace()  # no notifications_sound_enabled
        app.notify("x")  # should not raise
        assert app.super_notified

    def test_notify_sound_failure_is_swallowed(self):
        """play_notification_sound raising must not break notify."""
        import unittest.mock as mock

        app = _FakeApp()
        app._cfg = types.SimpleNamespace(notifications_sound_enabled=True)
        # notify imports play_notification_sound from pentool.core.notification_sound
        # at call time; patch it there so the sound branch raises.
        with mock.patch(
            "pentool.core.notification_sound.play_notification_sound",
            side_effect=RuntimeError("boom"),
        ):
            app.notify("x")  # should not raise
        assert app.super_notified
