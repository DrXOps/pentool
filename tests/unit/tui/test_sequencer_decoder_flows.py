"""Unit tests: sequencer/screen.py and decoder/screen.py — mounted in a tiny host App.

Each screen is composed inside a minimal Textual host (no PentoolApp, no
project, no network). Dialogs and workers are intercepted: push_screen /
run_worker are replaced by recorders, the captured callbacks and coroutines are
driven directly, and assertions read the rendered widgets (TextArea text,
Static render, RichLog lines) plus the captured notifications.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from textual.app import App
from textual.widgets import Input, Static, TextArea

from pentool.core.event_bus import EventBus, override_event_bus
from pentool.core.events import ProxyRequestDoneEvent
from pentool.tui.screens.decoder.screen import DecoderScreen
from pentool.tui.screens.sequencer.screen import SequencerScreen


class _SeqHost(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.menus: list[tuple] = []
        self._proxy_api = object()

    def compose(self):
        yield SequencerScreen(id="screen-sequencer")

    def show_context_menu(self, items, x, y, callback=None) -> None:
        self.menus.append((items, x, y, callback))


class _DecHost(App[None]):
    def __init__(self) -> None:
        super().__init__()
        self.menus: list[tuple] = []

    def compose(self):
        yield DecoderScreen(id="screen-decoder")

    def show_context_menu(self, items, x, y, callback=None) -> None:
        self.menus.append((items, x, y, callback))


def _text(widget: Static) -> str:
    return str(widget.render())


def _raw(widget: Static) -> str:
    return str(getattr(widget, "_Static__content", ""))


def _log_text(content_panel) -> str:
    return "\n".join(line.text for line in content_panel.content_widget.lines)


def _req(headers: dict | None = None, body: str | None = None, resp_headers: dict | None = None):
    response = None
    if body is not None or resp_headers is not None:
        response = SimpleNamespace(body=body or "", headers=resp_headers or {})
    return SimpleNamespace(headers=headers or {}, response=response)


class TestSequencerScreen:
    @pytest.mark.asyncio
    async def test_mount_header_and_source_selection(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            spec = screen.header_spec()
            assert [a.action for a in spec.state] == ["capture", "stop"]
            assert spec.state[0].enabled is True
            assert spec.state[1].enabled is False
            assert spec.counters == ()

            screen._seq.add_tokens_bulk(["abc", "def"])
            spec = screen.header_spec()
            assert spec.counters == ("2 tokens",)
            assert [a.action for a in spec.actions] == ["analyze", "load", "clear", "copy", "export"]
            assert screen.header_tab_selected("anything") is None

            button = screen.query_one("#btn-seq-source")
            assert button.label == "Manual input ▼"
            screen._on_source_selected("cookie")
            assert screen._source == "cookie"
            assert button.label == "Cookie header ▼"
            screen._on_source_selected("custom")
            assert screen._source == "custom"
            assert button.label == "custom ▼"

    @pytest.mark.asyncio
    async def test_open_source_menu_marks_current_selection(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            button = screen.query_one("#btn-seq-source")

            screen._open_source_menu(button)

            items, x, y, callback = app.menus[-1]
            values = [value for value, _label in items]
            labels = [label for _value, label in items]
            assert values == ["manual", "proxy", "cookie", "body_regex"]
            assert labels[0] == "✓ Manual input"
            assert labels[1] == "  Proxy param"
            assert callback == screen._on_source_selected
            assert x == button.region.x
            assert y == button.region.y + 1

    @pytest.mark.asyncio
    async def test_start_capture_validation_and_attach(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            attach = MagicMock()
            screen._attach_proxy_hook = attach  # type: ignore[method-assign]
            refresh = MagicMock()
            screen.refresh_header = refresh  # type: ignore[method-assign]
            param_input = screen.query_one("#seq-param-input", Input)

            screen._start_capture()
            assert "(info)" in str(notify.call_args) or notify.call_args.kwargs.get("severity") == "info"
            assert "Switch to Proxy/Cookie/Body source" in notify.call_args.args[0]
            assert screen._capturing is False

            screen._source = "proxy"
            param_input.value = ""
            screen._start_capture()
            assert "Enter param/cookie name to capture" in notify.call_args.args[0]
            assert screen._capturing is False

            screen._source = "body_regex"
            screen._start_capture()
            assert "Enter regex pattern for body extraction" in notify.call_args.args[0]

            app._proxy_api = None  # type: ignore[attr-defined]
            screen._source = "proxy"
            param_input.value = "sid"
            screen._start_capture()
            assert "Proxy not available" in notify.call_args.args[0]
            attach.assert_not_called()

            app._proxy_api = object()  # type: ignore[attr-defined]
            screen._source = "cookie"
            param_input.value = " sid "
            screen._start_capture()
            assert screen._capturing is True
            assert screen._capture_param == "sid"
            attach.assert_called_once()
            attach.call_args.args[1:] == ("sid", "cookie")
            assert "Capturing 'sid' (cookie) from Proxy" in notify.call_args.args[0]
            refresh.assert_called()

    @pytest.mark.asyncio
    async def test_start_capture_swallows_attach_errors(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.notify_user = MagicMock()  # type: ignore[method-assign]
            screen._attach_proxy_hook = MagicMock(side_effect=RuntimeError("bus down"))  # type: ignore[method-assign]
            screen._source = "proxy"
            screen.query_one("#seq-param-input", Input).value = "sid"

            screen._start_capture()

            assert screen._capturing is True

    def test_unmounted_source_selection_does_not_raise(self) -> None:
        screen = SequencerScreen()
        screen._on_source_selected("proxy")
        assert screen._source == "proxy"

    @pytest.mark.asyncio
    async def test_proxy_hook_cookie_source(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock(side_effect=lambda fn: fn())  # type: ignore[method-assign]
            proxy_api = MagicMock()
            proxy_api.find_request.return_value = _req(headers={"Cookie": "session=abc123; other=1"})
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True
                screen._attach_proxy_hook(proxy_api, "session", "cookie")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))

                assert screen._seq.tokens == ["abc123"]
                assert screen.call_from_thread.call_count == 1
                assert "Captured:" in _text(screen.query_one("#seq-counter", Static))
                assert "1" in _text(screen.query_one("#seq-counter", Static))

                # while not capturing the hook returns early
                screen._capturing = False
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r2"))
                assert proxy_api.find_request.call_count == 1

    @pytest.mark.asyncio
    async def test_proxy_hook_cookie_source_skips_unknown_request(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock()  # type: ignore[method-assign]
            proxy_api = MagicMock()
            proxy_api.find_request.return_value = None
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True
                screen._attach_proxy_hook(proxy_api, "session", "cookie")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))
                assert screen._seq.tokens == []
                screen.call_from_thread.assert_not_called()

    @pytest.mark.asyncio
    async def test_proxy_hook_body_regex_source(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock(side_effect=lambda fn: fn())  # type: ignore[method-assign]
            proxy_api = MagicMock()
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True

                proxy_api.find_request.return_value = _req(body="prefix token=Abc123 suffix")
                screen._attach_proxy_hook(proxy_api, r"token=([A-Za-z0-9]+)", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))
                assert screen.call_from_thread.call_count == 1
                assert screen._seq.tokens == ["Abc123"], "a body_regex match must be stored as a token"

                proxy_api.find_request.return_value = _req(body="xx ABC9 yy")
                screen._attach_proxy_hook(proxy_api, r"[A-Z]{3}\d", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r2"))
                assert screen.call_from_thread.call_count == 2
                assert screen._seq.tokens == ["Abc123", "ABC9"], "body_regex tokens must accumulate in order"

                proxy_api.find_request.return_value = _req(body="no match here")
                screen._attach_proxy_hook(proxy_api, "token=(\\w+)", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r3"))

                proxy_api.find_request.return_value = _req(body="bad regex body")
                screen._attach_proxy_hook(proxy_api, "([", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r4"))

                proxy_api.find_request.return_value = _req()
                screen._attach_proxy_hook(proxy_api, "token=(\\w+)", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r5"))

                proxy_api.find_request.return_value = _req(body="")
                screen._attach_proxy_hook(proxy_api, "token=(\\w+)", "body_regex")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r6"))

                # only the two matching responses trigger the counter refresh
                assert screen.call_from_thread.call_count == 2
                assert screen._seq.tokens == ["Abc123", "ABC9"], "non-matching/empty/broken bodies must not add tokens"

    @pytest.mark.asyncio
    async def test_proxy_hook_proxy_source_fallback(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock(side_effect=lambda fn: fn())  # type: ignore[method-assign]
            proxy_api = MagicMock()
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True
                screen._attach_proxy_hook(proxy_api, "session", "proxy")

                proxy_api.find_request.return_value = _req(headers={"Cookie": "session=tok1"})
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))
                assert screen._seq.tokens == ["tok1"]

                proxy_api.find_request.return_value = _req(
                    headers={}, body="", resp_headers={"Set-Cookie": "session=tok2; Path=/"}
                )
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r2"))
                assert screen._seq.tokens[-1] == "tok2"

                proxy_api.find_request.return_value = _req(
                    headers={}, body="", resp_headers={"Authorization": "session=tok3"}
                )
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r3"))
                assert screen._seq.tokens[-1] == "tok3"

                proxy_api.find_request.return_value = _req(headers={"Cookie": ""}, body="", resp_headers={})
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r4"))
                assert len(screen._seq.tokens) == 3

                proxy_api.find_request.return_value = _req()
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r5"))
                assert len(screen._seq.tokens) == 3

    @pytest.mark.asyncio
    async def test_proxy_hook_exception_is_swallowed(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock()  # type: ignore[method-assign]
            proxy_api = MagicMock()
            proxy_api.find_request.side_effect = RuntimeError("api broken")
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True
                screen._attach_proxy_hook(proxy_api, "session", "cookie")
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))
                assert screen._seq.tokens == []
                screen.call_from_thread.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_capture_unsubscribes_and_notifies(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            refresh = MagicMock()
            screen.refresh_header = refresh  # type: ignore[method-assign]
            proxy_api = MagicMock()
            proxy_api.find_request.return_value = _req(headers={"Cookie": "session=tok"})
            bus = EventBus()
            with override_event_bus(bus):
                screen._capturing = True
                screen._attach_proxy_hook(proxy_api, "session", "cookie")
                screen._stop_capture()
                assert screen._capturing is False
                assert notify.call_args.args[0] == "Capture stopped"
                refresh.assert_called()
                # the hook is unsubscribed: re-enabling capture does not invoke it
                screen._capturing = True
                bus.emit(ProxyRequestDoneEvent(source="proxy", request_id="r1"))
                assert proxy_api.find_request.call_count == 0
                assert screen._seq.tokens == []

    @pytest.mark.asyncio
    async def test_stop_capture_tolerates_unsubscribe_and_header_errors(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            screen.refresh_header = MagicMock(side_effect=RuntimeError("header gone"))  # type: ignore[method-assign]
            from textual.css.query import NoMatches

            screen.refresh_header = MagicMock(side_effect=NoMatches("header gone"))  # type: ignore[method-assign]
            broken_bus = SimpleNamespace(unsubscribe=MagicMock(side_effect=RuntimeError("bus closed")))
            import pentool.core.event_bus as eb_module

            original = eb_module.get_event_bus
            eb_module.get_event_bus = lambda: broken_bus  # type: ignore[assignment]
            try:
                screen._stop_capture()
            finally:
                eb_module.get_event_bus = original  # type: ignore[assignment]
            assert screen._capturing is False
            assert notify.call_args.args[0] == "Capture stopped"

    @pytest.mark.asyncio
    async def test_update_counter_and_unmounted_counter(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen._seq.add_tokens_bulk(["a", "b", "c"])
            screen._update_counter()
            assert "Captured:" in _text(screen.query_one("#seq-counter", Static))
            assert "3" in _text(screen.query_one("#seq-counter", Static))

        unmounted = SequencerScreen()
        unmounted._update_counter()
        assert unmounted._seq.count == 0

    @pytest.mark.asyncio
    async def test_load_tokens_file_and_load_dialog(self, tmp_path: Path) -> None:
        tokens = tmp_path / "tokens.txt"
        tokens.write_text("tok1\ntok2\n\n", encoding="utf-8")
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            pushed: list[tuple] = []

            def fake_push(screen_obj, callback=None, **kwargs):
                pushed.append((screen_obj, callback))

            app.push_screen = fake_push  # type: ignore[method-assign]
            screen._load_file()
            dialog, callback = pushed[-1]
            assert type(dialog).__name__ == "FileSelectorDialog"
            callback(None)
            callback(str(tmp_path / "missing.txt"))

            worker = MagicMock()
            screen.run_worker = worker  # type: ignore[method-assign]
            callback(str(tokens))
            coro = worker.call_args.args[0]
            assert worker.call_args.kwargs == {"exclusive": False, "name": "sequencer-load-tokens"}
            await coro
            assert screen._seq.tokens == ["tok1", "tok2"]
            assert screen.query_one("#seq-token-area", TextArea).text == "tok1\ntok2"
            assert "Loaded 2 tokens from tokens.txt" in notify.call_args.args[0]

            await screen._load_tokens_file(str(tmp_path / "absent.txt"))
            err.assert_called_once()
            assert err.call_args.args[1] == "Load failed"

    @pytest.mark.asyncio
    async def test_action_analyze_renders_report_and_gauge(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            screen.query_one("#seq-token-area", TextArea).load_text("alpha123\nalpha123\nbeta456")

            screen.action_analyze()

            assert screen._seq.count == 3
            log = screen.query_one("#seq-analysis-log").content_widget
            assert len(log.lines) > 5
            assert any("Duplicates" in line.text for line in log.lines)
            summary = _text(screen.query_one("#seq-summary", Static))
            assert "Tokens: 3" in summary
            gauge = _text(screen.query_one("#seq-gauge", Static))
            assert "bits" in gauge
            assert "WEAK" in _text(screen.query_one("#seq-assessment", Static))
            assert "Entropy:" in _text(screen.query_one("#seq-bits-label", Static))

    @pytest.mark.asyncio
    async def test_action_analyze_empty_and_error_paths(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            screen.action_analyze()
            assert notify.call_args.args[0] == "No tokens to analyze"
            assert notify.call_args.kwargs.get("severity") == "warning"

            screen.query_one("#seq-token-area", TextArea).load_text("tok123")
            screen._seq.analyze = MagicMock(side_effect=RuntimeError("analysis failed"))  # type: ignore[method-assign]
            screen.action_analyze()
            err.assert_called_once()
            assert err.call_args.args[1] == "Analyze error"

    def test_render_report_and_gauge_on_unmounted_screen(self) -> None:
        screen = SequencerScreen()
        screen._seq.add_tokens_bulk(["abc123", "xyz789"])
        report = screen._seq.analyze()

        screen._render_report(report)  # NoMatches swallowed inside
        screen._render_gauge(report)  # NoMatches swallowed inside
        assert report.token_count == 2

    @pytest.mark.asyncio
    async def test_render_gauge_colour_thresholds(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            cases = [
                (10.0, "WEAK", "bold red"),
                (50.0, "MODERATE", "yellow"),
                (100.0, "STRONG", "bold green"),
                (200.0, "UNKNOWN", "green"),
            ]
            for bits, assessment, expected_colour in cases:
                fake = SimpleNamespace(
                    effective_bits=bits,
                    assessment=assessment,
                    mean_entropy=1.0,
                    avg_length=2.0,
                    mean_total_bits=2.0,
                )
                screen._render_gauge(fake)
                colour_family = expected_colour.split()[-1]
                gauge_widget = screen.query_one("#seq-gauge", Static)
                assert colour_family in _raw(gauge_widget)
                assert str(int(bits)) in _text(gauge_widget)
                assessment_widget = screen.query_one("#seq-assessment", Static)
                assert colour_family in _raw(assessment_widget)
                assert _text(assessment_widget) == assessment

    @pytest.mark.asyncio
    async def test_action_clear_tokens_on_unmounted_screen(self) -> None:
        unmounted = SequencerScreen()
        unmounted._seq.add_token("x")

        unmounted.action_clear_tokens()

        assert unmounted._seq.count == 0

    @pytest.mark.asyncio
    async def test_action_clear_tokens_on_mounted_screen_clears_panels_and_gauge(self) -> None:
        """Clear on a mounted screen must not raise WrongType and must empty every analysis view."""
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.query_one("#seq-token-area", TextArea).load_text("alpha123\nalpha123\nbeta456")
            screen.action_analyze()
            log = screen.query_one("#seq-analysis-log").content_widget
            assert len(log.lines) > 0, "precondition: the analysis panel has rendered content"
            assert "bits" in _text(screen.query_one("#seq-gauge", Static))
            assert _text(screen.query_one("#seq-assessment", Static)).strip()

            screen.action_clear_tokens()

            assert screen._seq.count == 0
            assert screen.query_one("#seq-token-area", TextArea).text == ""
            assert len(screen.query_one("#seq-analysis-log").content_widget.lines) == 0, (
                "the analysis panel still shows the previous report"
            )
            assert _text(screen.query_one("#seq-counter", Static)) == "Captured: 0"
            assert "Add tokens manually" in _text(screen.query_one("#seq-summary", Static))
            assert _text(screen.query_one("#seq-gauge", Static)).strip() == ""
            assert _text(screen.query_one("#seq-assessment", Static)).strip() == ""
            assert _text(screen.query_one("#seq-bits-label", Static)).strip() == ""

    @pytest.mark.asyncio
    async def test_copy_report_and_export_report(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            screen._export_report()
            assert "No tokens to export" in notify.call_args.args[0]

            screen._seq.add_tokens_bulk(["abc123", "abc123", "xyz789"])
            clipboard = MagicMock(return_value=True)
            monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", clipboard)
            screen._copy_report()
            assert "Report copied" in notify.call_args.args[0]
            assert "Tokens: 3" in clipboard.call_args.args[0]

            clipboard.return_value = False
            screen._copy_report()
            assert notify.call_count == 2

            clipboard.side_effect = RuntimeError("no clipboard")
            screen._copy_report()
            assert err.call_args.args[1] == "Copy failed"

            pushed: list[tuple] = []
            app.push_screen = lambda screen_obj, callback=None, **kwargs: pushed.append((screen_obj, callback))  # type: ignore[method-assign]
            worker = MagicMock()
            screen.run_worker = worker  # type: ignore[method-assign]
            screen._export_report()
            _dialog, callback = pushed[-1]
            callback(None)
            target = tmp_path / "report"
            callback(str(target))
            coro = worker.call_args.args[0]
            assert worker.call_args.kwargs == {"exclusive": False, "name": "sequencer-export-report"}
            await coro

            written = tmp_path / "report.txt"
            assert written.exists()
            content = written.read_text(encoding="utf-8")
            assert "PENTOOL — Sequencer Analysis Report" in content
            assert "Token Count:  3" in content
            assert "Duplicates:   1" in content
            assert "── FIPS 140-2 Statistical Tests ──" in content
            assert "── Tokens ──" in content
            assert "  abc123" in content
            assert "Report exported → report.txt" in notify.call_args.args[0]

            await screen._write_report_file(str(tmp_path / "no_dir" / "x.txt"), "data")
            assert err.call_args.args[1] == "Export failed"

    @pytest.mark.asyncio
    async def test_export_report_fips_rows_and_insufficient_data(self, tmp_path: Path) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.notify_user = MagicMock()  # type: ignore[method-assign]
            screen._seq.add_token("t")
            pushed: list[tuple] = []
            app.push_screen = lambda screen_obj, callback=None, **kwargs: pushed.append((screen_obj, callback))  # type: ignore[method-assign]
            worker = MagicMock()
            screen.run_worker = worker  # type: ignore[method-assign]

            base = {
                "token_count": 1,
                "min_length": 1,
                "max_length": 1,
                "avg_length": 1.0,
                "charset_estimate": 10,
                "mean_entropy": 1.0,
                "mean_total_bits": 1.0,
                "effective_bits": 1.0,
                "duplicates": 0,
                "assessment": "WEAK",
                "tokens": ["t"],
            }
            fips_row = SimpleNamespace(
                status="PASS", name="Frequency", value=0.5, threshold_low=None, threshold_high=1.0, passed=True
            )
            report = SimpleNamespace(**base, fips_results=[fips_row])
            screen._seq.analyze = MagicMock(return_value=report)  # type: ignore[method-assign]
            screen._export_report()
            _dialog, callback = pushed[-1]
            callback(str(tmp_path / "fips"))
            await worker.call_args.args[0]
            content = (tmp_path / "fips.txt").read_text(encoding="utf-8")
            assert "range=—–1.0" in content
            assert "Overall: ALL PASS" in content

            empty_report = SimpleNamespace(**base, fips_results=[])
            screen._seq.analyze = MagicMock(return_value=empty_report)  # type: ignore[method-assign]
            screen._export_report()
            _dialog, callback = pushed[-1]
            callback(str(tmp_path / "empty"))
            await worker.call_args.args[0]
            content = (tmp_path / "empty.txt").read_text(encoding="utf-8")
            assert "(insufficient data)" in content

    @pytest.mark.asyncio
    async def test_add_token_updates_counter_and_unmount_stops_capture(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.call_from_thread = MagicMock(side_effect=lambda fn: fn())  # type: ignore[method-assign]

            screen.add_token("tok-1")

            assert screen._seq.tokens == ["tok-1"]
            assert screen.call_from_thread.call_count == 1

            stop = MagicMock()
            screen._stop_capture = stop  # type: ignore[method-assign]
            screen.on_unmount()
            stop.assert_called_once_with()


class TestDecoderScreen:
    @pytest.mark.asyncio
    async def test_mount_header_and_initial_state(self) -> None:
        from pentool.api.decoder_api import OP_LABELS

        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            spec = screen.header_spec()
            assert [a.action for a in spec.actions] == ["run", "add_step", "clear_chain", "swap", "smart"]
            assert screen._selected_op == OP_LABELS[0]
            assert screen._chain == []
            assert _text(screen.query_one("#dec-chain-display", Static)) == "(empty)"

    @pytest.mark.asyncio
    async def test_op_menu_selection_updates_button(self) -> None:
        from pentool.api.decoder_api import OP_LABELS

        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            button = screen.query_one("#btn-dec-op-select")

            screen._open_op_menu(button)
            items, x, y, callback = app.menus[-1]
            assert [value for value, _label in items] == OP_LABELS
            assert items[0][1] == f"✓ {OP_LABELS[0]}"
            assert items[1][1] == f"  {OP_LABELS[1]}"
            assert callback == screen._on_op_selected
            assert x == button.region.x
            assert y == button.region.y + 1

            screen.on_btn_dec_op_select(SimpleNamespace(button=button))
            assert len(app.menus) == 2

            screen._on_op_selected(OP_LABELS[2])
            assert screen._selected_op == OP_LABELS[2]
            assert button.label == f"{OP_LABELS[2]} ▼"

    def test_op_selection_unmounted_does_not_raise(self) -> None:
        screen = DecoderScreen()
        screen._on_op_selected("Custom Op")
        assert screen._selected_op == "Custom Op"

    @pytest.mark.asyncio
    async def test_add_and_clear_chain_updates_display(self) -> None:
        from pentool.api.decoder_api import OP_LABELS

        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen._on_op_selected(OP_LABELS[0])
            screen._add_step()
            assert screen._chain == [OP_LABELS[0]]
            assert _text(screen.query_one("#dec-chain-display", Static)) == OP_LABELS[0]

            screen._on_op_selected(OP_LABELS[1])
            screen._add_step()
            assert screen._chain == [OP_LABELS[0], OP_LABELS[1]]
            assert _text(screen.query_one("#dec-chain-display", Static)) == f"{OP_LABELS[0]} → {OP_LABELS[1]}"

            screen._on_op_selected("")
            screen._add_step()
            assert len(screen._chain) == 2

            steps_log = screen.query_one("#dec-steps-log").content_widget
            steps_log.write("old step")
            screen._clear_chain()
            assert screen._chain == []
            assert _text(screen.query_one("#dec-chain-display", Static)) == "(empty)"
            assert len(steps_log.lines) == 0

    def test_chain_helpers_on_unmounted_screen(self) -> None:
        screen = DecoderScreen()
        screen._selected_op = "X"
        screen._add_step()
        assert screen._chain == ["X"]
        screen._update_chain_display()
        screen._clear_chain()
        assert screen._chain == []

    @pytest.mark.asyncio
    async def test_add_step_tolerates_display_error(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen._update_chain_display = MagicMock(side_effect=RuntimeError("display broken"))  # type: ignore[method-assign]
            screen._selected_op = "Op"

            screen._add_step()

            assert screen._chain == ["Op"]

    @pytest.mark.asyncio
    async def test_clear_chain_tolerates_missing_steps_log(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen._chain = ["A"]
            real_query = screen.query_one

            def query(selector, *args, **kwargs):
                if selector == "#dec-steps-log":
                    from textual.css.query import NoMatches

                    raise NoMatches("log missing")
                return real_query(selector, *args, **kwargs)

            screen.query_one = query  # type: ignore[method-assign]
            screen._clear_chain()
            assert screen._chain == []

    @pytest.mark.asyncio
    async def test_swap_io_exchanges_panel_texts(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            inp = screen.query_one("#dec-input").content_widget
            out = screen.query_one("#dec-output").content_widget
            inp.load_text("left")
            out.load_text("right")

            screen._swap_io()

            assert inp.text == "right"
            assert out.text == "left"

            screen.query_one = MagicMock(side_effect=RuntimeError("panels gone"))  # type: ignore[method-assign]
            screen._swap_io()
            assert screen._chain == []

    def test_swap_io_unmounted_is_quiet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.tui.screens.decoder import screen as decoder_module

        log = MagicMock()
        monkeypatch.setattr(decoder_module, "logger", log)

        DecoderScreen()._swap_io()

        assert "_swap_io" in str(log.debug.call_args.args[0])

    @pytest.mark.asyncio
    async def test_smart_decode_known_encoding_updates_output_and_log(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen.query_one("#dec-input").content_widget.load_text("aGVsbG8=")

            screen._smart_decode()

            assert screen.query_one("#dec-output").content_widget.text == "hello"
            lines = _log_text(screen.query_one("#dec-steps-log")).splitlines()
            joined = "\n".join(lines)
            assert "Smart decode chain:" in joined
            assert "Step 1" in joined

    @pytest.mark.asyncio
    async def test_smart_decode_no_encoding_and_empty_input(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]

            screen._smart_decode()
            assert "Input is empty" in notify.call_args.args[0]

            screen.query_one("#dec-input").content_widget.load_text("hello")
            screen._smart_decode()
            assert screen.query_one("#dec-output").content_widget.text == "hello"
            lines = _log_text(screen.query_one("#dec-steps-log")).splitlines()
            assert any("no known encoding detected" in line for line in lines)

    @pytest.mark.asyncio
    async def test_smart_decode_loop_guards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pentool.api import decoder_api

        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen.query_one("#dec-input").content_widget.load_text("start")

            # encode_op returning the same text stops the chain
            monkeypatch.setattr(decoder_api, "detect_encoding", lambda text: "Same Op")
            monkeypatch.setattr(decoder_api, "encode_op", lambda op, text: text)
            screen._smart_decode()
            lines = _log_text(screen.query_one("#dec-steps-log")).splitlines()
            assert any("no known encoding detected" in line for line in lines)

            # encode_op raising stops the chain too
            monkeypatch.setattr(decoder_api, "encode_op", MagicMock(side_effect=RuntimeError("boom")))
            screen._smart_decode()
            assert screen.query_one("#dec-output").content_widget.text == "start"

            # the loop is bounded to 8 steps
            counter = {"n": 0}

            def step_encode(op: str, text: str) -> str:
                counter["n"] += 1
                return f"{text}+{counter['n']}"

            monkeypatch.setattr(decoder_api, "encode_op", step_encode)
            screen._smart_decode()
            assert screen.query_one("#dec-output").content_widget.text == "start+1+2+3+4+5+6+7+8"

    @pytest.mark.asyncio
    async def test_smart_decode_error_path(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]
            screen.query_one = MagicMock(side_effect=RuntimeError("query exploded"))  # type: ignore[method-assign]

            screen._smart_decode()

            err.assert_called_once()
            assert err.call_args.args[1] == "Smart decode error"

    @pytest.mark.asyncio
    async def test_run_chain_single_operation_and_errors(self) -> None:
        from pentool.api.decoder_api import OP_LABELS, encode_op

        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            screen.action_run_chain()
            assert "Input is empty" in notify.call_args.args[0]

            screen.query_one("#dec-input").content_widget.load_text("a b")
            screen._on_op_selected(OP_LABELS[0])
            screen.action_run_chain()
            expected = encode_op(OP_LABELS[0], "a b")
            assert screen.query_one("#dec-output").content_widget.text == expected
            lines = _log_text(screen.query_one("#dec-steps-log")).splitlines()
            assert any("Chain:" in line for line in lines)

            screen._selected_op = "No Such Op"
            screen.action_run_chain()
            assert err.call_args.args[1] == "Encode error"

    @pytest.mark.asyncio
    async def test_run_chain_with_error_step_and_outer_error(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            screen.query_one("#dec-input").content_widget.load_text("not-base64!!")
            screen._chain = ["Base64 Decode"]
            screen.action_run_chain()
            output = screen.query_one("#dec-output").content_widget.text
            assert "[error" in output
            lines = _log_text(screen.query_one("#dec-steps-log")).splitlines()
            assert any("error" in line for line in lines)

            screen.query_one = MagicMock(side_effect=RuntimeError("query exploded"))  # type: ignore[method-assign]
            screen.action_run_chain()
            assert err.call_args.args[1] == "Run error"

    @pytest.mark.asyncio
    async def test_copy_result_and_clear_all(self, monkeypatch: pytest.MonkeyPatch) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]

            clipboard = MagicMock(return_value=True)
            monkeypatch.setattr("pentool.utils.copy_as.copy_to_clipboard", clipboard)

            screen.action_copy_result()
            assert "Nothing to copy" in notify.call_args.args[0]

            screen.query_one("#dec-output").content_widget.load_text("result-text")
            screen.action_copy_result()
            assert "Result copied" in notify.call_args.args[0]
            clipboard.assert_called_once_with("result-text")

            clipboard.side_effect = RuntimeError("clipboard exploded")
            screen.action_copy_result()
            assert err.call_args.args[1] == "Copy failed"

            screen._chain = ["URL Encode"]
            screen.query_one("#dec-input").content_widget.load_text("in")
            screen.query_one("#dec-steps-log").content_widget.write("step")
            screen.action_clear_all()
            assert screen._chain == []
            assert screen.query_one("#dec-input").content_widget.text == ""
            assert screen.query_one("#dec-output").content_widget.text == ""
            assert len(screen.query_one("#dec-steps-log").content_widget.lines) == 0
            assert _text(screen.query_one("#dec-chain-display", Static)) == "(empty)"

    def test_clear_all_and_load_text_on_unmounted_screen_are_quiet_noops(self) -> None:
        screen = DecoderScreen()
        screen._chain = ["A"]

        screen.action_clear_all()
        assert screen._chain == ["A"]

        screen.load_text("payload")
        assert screen._chain == ["A"]

    @pytest.mark.asyncio
    async def test_load_text_resets_output_and_steps(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen.query_one("#dec-output").content_widget.load_text("old output")
            screen.query_one("#dec-steps-log").content_widget.write("old step")

            screen.load_text("fresh input")

            assert screen.query_one("#dec-input").content_widget.text == "fresh input"
            assert screen.query_one("#dec-output").content_widget.text == ""
            assert len(screen.query_one("#dec-steps-log").content_widget.lines) == 0

    @pytest.mark.asyncio
    async def test_format_toggle_handler_is_noop(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            result = screen.on_dec_toggle_format(SimpleNamespace(panel=None))
            assert result is None
            assert screen._chain == []


class TestSequencerExtraBranches:
    @pytest.mark.asyncio
    async def test_tool_action_button_dispatches_header_action(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            notify = MagicMock()
            screen.notify_user = notify  # type: ignore[method-assign]
            screen.refresh_header = MagicMock()  # type: ignore[method-assign]

            screen._on_tool_action(SimpleNamespace(button=SimpleNamespace(data_action="analyze")))

            assert "No tokens to analyze" in notify.call_args.args[0]
            screen.refresh_header.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_source_button_press_opens_menu(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            fake_button = SimpleNamespace(region=SimpleNamespace(x=3, y=4))

            screen.on_btn_seq_source(SimpleNamespace(button=fake_button))

            assert len(app.menus) == 1
            items, x, y, _cb = app.menus[0]
            assert x == 3
            assert y == 5
            assert items[0][1] == "✓ Manual input"

    @pytest.mark.asyncio
    async def test_load_tokens_file_screen_update_error_is_swallowed(self, tmp_path: Path) -> None:
        tokens = tmp_path / "tokens.txt"
        tokens.write_text("tok1\n", encoding="utf-8")
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]
            screen._seq.add_from_text = MagicMock(side_effect=RuntimeError("token store broken"))  # type: ignore[method-assign]

            await screen._load_tokens_file(str(tokens))

            err.assert_called_once()
            assert err.call_args.args[1] == "Load failed"

    @pytest.mark.asyncio
    async def test_export_callback_error_reports_export_failed(self) -> None:
        app = _SeqHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(SequencerScreen)
            screen.notify_user = MagicMock()  # type: ignore[method-assign]
            err = MagicMock()
            screen.err = err  # type: ignore[method-assign]
            screen._seq.add_token("tok")
            pushed: list[tuple] = []
            app.push_screen = lambda screen_obj, callback=None, **kwargs: pushed.append((screen_obj, callback))  # type: ignore[method-assign]
            screen._seq.analyze = MagicMock(side_effect=RuntimeError("analysis exploded"))  # type: ignore[method-assign]

            screen._export_report()
            _dialog, callback = pushed[-1]
            callback("/tmp/whatever.txt")

            err.assert_called_once()
            assert err.call_args.args[1] == "Export failed"


class TestDecoderExtraBranches:
    @pytest.mark.asyncio
    async def test_tool_action_button_dispatches_header_action(self) -> None:
        app = _DecHost()
        async with app.run_test() as pilot:
            await pilot.pause()
            screen = app.query_one(DecoderScreen)
            screen.refresh_header = MagicMock()  # type: ignore[method-assign]
            screen._selected_op = "URL Encode"

            screen._on_tool_action(SimpleNamespace(button=SimpleNamespace(data_action="add_step")))

            assert screen._chain == ["URL Encode"]
            screen.refresh_header.assert_called_once_with()

    def test_render_steps_on_unmounted_screen_is_quiet(self) -> None:
        screen = DecoderScreen()
        screen._render_steps(["URL Encode"], ["in", "out"])
        screen._render_steps(["Base64 Decode"], ["in", "[error in 'Base64 Decode']"])
        assert screen._chain == []
