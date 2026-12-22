"""E2E scenario M4: real mouse clicks on the Intruder tab's attack controls.

Every control is pressed with `pilot.click` on the real `#btn-tab-start-<tab>` /
`#btn-tab-stop-<tab>` widgets; the HTTP transport is the only mocked boundary
(fake client injected through `IntruderAPI(http_client=...)`).
"""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import Input, Static

from pentool.api.intruder_api import IntruderAPI
from pentool.core.event_bus import reset_event_bus
from pentool.tui.app import PentoolApp
from pentool.tui.dialogs.intruder_generate import GenerateDialog
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest, ParsedResponse

TEMPLATE = "GET /?id=§1§ HTTP/1.1\r\nHost: target.test\r\n\r\n"


class _FakeClient:
    """Offline HTTP transport: records parsed requests and answers 200 OK."""

    def __init__(self, delay: float = 0.3) -> None:
        self.requests: list[ParsedRequest] = []
        self.delay = delay

    async def send(self, req: ParsedRequest) -> ParsedResponse:
        self.requests.append(req)
        if self.delay:
            await asyncio.sleep(self.delay)
        return ParsedResponse(
            status=200,
            headers={"Content-Type": "text/plain"},
            body=f"ok:{req.path}",
        )


async def _settle(pilot, frames: int = 120, until=None, delay: float = 0.05) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause(delay)


def _render_text(widget) -> str:
    rendered = widget.render()
    return str(getattr(rendered, "plain", rendered))


def _modal(app, cls):
    return next((screen for screen in app.screen_stack if isinstance(screen, cls)), None)


def _toast_texts(app, severity: str | None = None) -> list[str]:
    from textual.widgets._toast import Toast

    texts: list[str] = []
    for toast in app.query(Toast):
        if severity is not None and f"-{severity}" not in toast.classes:
            continue
        texts.append(_render_text(toast))
    return texts


async def _open_intruder(pilot) -> tuple[IntruderScreen, str]:
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("I")
    screen = None
    for _ in range(150):
        await pilot.pause()
        hits = app.query(IntruderScreen)
        if hits:
            screen = hits.first()
            break
    assert screen is not None, "IntruderScreen did not mount after the I hotkey"
    tab_id = ""
    for _ in range(250):
        await pilot.pause()
        tab = screen._active_tab
        tab_id = screen._active_tab_id or ""
        if (
            tab is not None
            and tab_id
            and screen.query(f"#results-table-{tab_id}")
            and screen.query(f"#btn-tab-start-{tab_id}")
        ):
            break
    tab = screen._active_tab
    assert tab is not None and tab_id, "Intruder did not mount with an active tab"
    assert screen.query(f"#results-table-{tab_id}"), "the Intruder tab body did not mount"
    return screen, tab_id


async def _set_template(screen: IntruderScreen, pilot, tab_id: str, template: str) -> None:
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    editor = screen._template_editor(tab).content_widget
    editor.load_text(template)
    await _settle(pilot, 80, until=lambda: editor.text == template)
    assert editor.text == template, f"template not loaded: {editor.text!r}"


async def _generate_numeric(app, pilot, screen: IntruderScreen, tab_id: str, count: int) -> None:
    await pilot.click(f"#btn-payload-generate-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        dialog = _modal(app, GenerateDialog)
        if dialog is not None:
            break
    assert dialog is not None, "Generate dialog did not open"
    dialog.query_one("#gen-start", Input).value = "1"
    dialog.query_one("#gen-end", Input).value = str(count + 1)
    dialog.query_one("#gen-step", Input).value = "1"
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-gen-ok"))
    await _settle(pilot, 150, until=lambda: _modal(app, GenerateDialog) is None)
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    await _settle(pilot, 100, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) == count)
    assert len(list(tab.payload_sources[0])) == count


def _install_client(screen: IntruderScreen, client: _FakeClient) -> None:
    screen._api = IntruderAPI(db_path="", http_client=client)


@pytest.mark.e2e
class TestMouseIntruderControls:
    async def test_click_start_runs_attack_and_finishes_with_rows(self) -> None:
        """M4: a real click on #btn-tab-start starts the attack; it finishes with rows and resets to Start."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 8)
            client = _FakeClient(delay=0.3)
            _install_client(screen, client)
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
            stop_btn = screen.query_one(f"#btn-tab-stop-{tab_id}", ToolbarButton)
            table = screen.query_one(f"#results-table-{tab_id}")

            await pilot.click(start_btn)
            await _settle(pilot, 100, until=lambda: tab.running)
            assert tab.running is True, "clicking Start did not run the attack"
            assert start_btn.label == "▮▮ Pause", f"running label: {start_btn.label!r}"
            assert stop_btn.disabled is False, "Stop is disabled while the attack runs"

            await _settle(
                pilot,
                300,
                until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 8,
            )
            await _settle(pilot, 100, until=lambda: table.row_count == 8)
            assert table.row_count == 8, f"table has {table.row_count} rows"
            assert all(str(table.get_row_at(i)[2]) == "200" for i in range(table.row_count))
            assert start_btn.label == "▶ Start", f"finished label: {start_btn.label!r}"
            assert stop_btn.disabled is True, "Stop is still enabled after the attack finished"
            progress = screen.query_one(f"#progress-label-{tab_id}", Static)
            assert _render_text(progress) == "8/8", f"progress: {_render_text(progress)!r}"
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-PAUSE-BUTTON: clicking the Pause-labelled control "
        "(#btn-tab-start, data_action='start') calls _header_start_or_resume -> "
        "action_start_attack, a no-op while tab.running is True; only Ctrl+P pauses",
    )
    async def test_click_pause_control_pauses_the_attack(self) -> None:
        """M4: clicking the Pause control must set tab.paused and show ▶▶ Resume."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 20)
            _install_client(screen, _FakeClient(delay=0.35))
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
            table = screen.query_one(f"#results-table-{tab_id}")

            await pilot.click(start_btn)
            await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
            assert start_btn.label == "▮▮ Pause"

            await pilot.click(start_btn)
            await pilot.pause()
            assert tab.paused is True, (
                f"clicking the Pause control did not pause (paused={tab.paused}, label={start_btn.label!r})"
            )
            assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-RESUME-BUTTON: clicking the Resume-labelled control "
        "(#btn-tab-start, data_action='start') while paused calls _header_start_or_resume -> "
        "action_resume -> action_start_attack, which returns immediately because tab.running "
        "is still True, so the attack never resumes",
    )
    async def test_click_resume_control_resumes_the_attack(self) -> None:
        """M4: after a real pause, clicking the Resume control must clear tab.paused."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 20)
            _install_client(screen, _FakeClient(delay=0.35))
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
            table = screen.query_one(f"#results-table-{tab_id}")

            await pilot.click(start_btn)
            await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
            screen.action_toggle_pause()
            await _settle(pilot, 60, until=lambda: tab.paused is True)
            assert tab.paused is True
            assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"

            await pilot.click(start_btn)
            await pilot.pause()
            assert tab.paused is False, (
                f"clicking the Resume control did not resume (paused={tab.paused}, label={start_btn.label!r})"
            )
            assert start_btn.label == "▮▮ Pause", f"resumed label: {start_btn.label!r}"
            assert app._exception is None

    async def test_click_stop_button_stops_attack_keeps_rows_and_status(self) -> None:
        """M4: clicking #btn-tab-stop stops the attack, resets the button and keeps partial rows."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 30)
            _install_client(screen, _FakeClient(delay=0.4))
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)
            stop_btn = screen.query_one(f"#btn-tab-stop-{tab_id}", ToolbarButton)
            table = screen.query_one(f"#results-table-{tab_id}")

            await pilot.click(start_btn)
            await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 2)
            assert tab.running is True, "attack did not start"
            assert stop_btn.disabled is False, "Stop is disabled while the attack runs"

            await pilot.click(stop_btn)
            await _settle(pilot, 100, until=lambda: not tab.running)
            await pilot.pause(0.5)
            assert tab.running is False, "clicking Stop did not stop the attack"
            assert tab.paused is False
            assert start_btn.label == "▶ Start", f"stopped label: {start_btn.label!r}"
            assert stop_btn.disabled is True, "Stop is still enabled after stopping"
            assert "Attack stopped" in " ".join(_toast_texts(app, "warning")), "no Attack stopped toast"

            done = len(tab.all_results)
            assert 0 < done < 30, f"stopped attack kept {done} results (expected partial)"
            assert table.row_count == done, f"table shows {table.row_count} rows, state has {done}"
            progress = screen.query_one(f"#progress-label-{tab_id}", Static)
            assert _render_text(progress) == f"{done}/30", f"progress: {_render_text(progress)!r}"
            assert app._exception is None

    async def test_click_start_without_payloads_warns_and_does_not_run(self) -> None:
        """M4: Start on a marked template with no payloads warns and starts nothing."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _settle(pilot, 80, until=lambda: bool(tab.payload_sources))
            assert list(tab.payload_sources[0]) == []

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(pilot, 100, until=lambda: bool(_toast_texts(app, "warning")))
            assert tab.running is False, "an attack started without payloads"
            assert tab.attack is None
            assert "No payloads configured" in " ".join(_toast_texts(app, "warning")), _toast_texts(app)
            assert app._exception is None
