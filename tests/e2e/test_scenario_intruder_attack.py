"""E2E scenarios S7/S9/S11: Intruder attack lifecycle, pause/resume/stop and AI gate.

The HTTP transport is the only mocked boundary: a fake client is injected into the
real `IntruderAPI` (the `http_client` constructor seam), so `IntruderAttack`,
`AttackRunner`, the tab state and all widgets are the production code.
"""

from __future__ import annotations

import asyncio

import pytest
from textual.widgets import Input, ListView, Static, Switch

from pentool.api.intruder_api import AttackType, IntruderAPI
from pentool.core.event_bus import reset_event_bus
from pentool.tui.app import PentoolApp
from pentool.tui.dialogs.intruder_generate import GenerateDialog
from pentool.tui.dialogs.intruder_smart_payloads import SmartPayloadsDialog
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.screens.settings.screen import SettingsScreen
from pentool.tui.widgets.gauge import GaugeBar
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest, ParsedResponse

TEMPLATE = "GET /?id=§1§ HTTP/1.1\r\nHost: target.test\r\n\r\n"


class _FakeClient:
    """Offline HTTP transport: records parsed requests and answers 200 OK."""

    def __init__(self, delay: float = 0.05) -> None:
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


async def _generate_numeric(app, pilot, screen: IntruderScreen, tab_id: str, start: int, end: int) -> None:
    await pilot.click(f"#btn-payload-generate-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        dialog = _modal(app, GenerateDialog)
        if dialog is not None:
            break
    assert dialog is not None, "Generate dialog did not open"
    dialog.query_one("#gen-start", Input).value = str(start)
    dialog.query_one("#gen-end", Input).value = str(end)
    dialog.query_one("#gen-step", Input).value = "1"
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-gen-ok"))
    await _settle(pilot, 150, until=lambda: _modal(app, GenerateDialog) is None)
    assert _modal(app, GenerateDialog) is None, "Generate dialog did not close"
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    await _settle(pilot, 100, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) > 0)
    assert list(tab.payload_sources[0]) == [str(v) for v in range(start, end)], (
        f"unexpected generated payloads: {list(tab.payload_sources[0])!r}"
    )


def _install_client(screen: IntruderScreen, client: _FakeClient) -> None:
    """Inject the fake HTTP transport through the real IntruderAPI seam."""
    screen._api = IntruderAPI(db_path="", http_client=client)


def _table(screen: IntruderScreen, tab_id: str):
    return screen.query_one(f"#results-table-{tab_id}")


def _toast_texts(app, severity: str | None = None) -> list[str]:
    from textual.widgets._toast import Toast

    texts: list[str] = []
    for toast in app.query(Toast):
        if severity is not None and f"-{severity}" not in toast.classes:
            continue
        texts.append(_render_text(toast))
    return texts


@pytest.mark.e2e
class TestIntruderAttack:
    async def test_sniper_three_payloads_progress_and_row3(self) -> None:
        """S7: Sniper with numeric payloads 1..3 → 3 rows, 3/3 progress, row 3 = payload 3 + 200."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            assert tab.attack_type == AttackType.SNIPER
            attack_btn = screen.query_one(f"#btn-attack-type-{tab_id}", ToolbarButton)
            assert "Sniper" in attack_btn.label, f"default attack type is not Sniper: {attack_btn.label!r}"

            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 1, 4)
            assert screen.query_one(f"#payload-count-label-{tab_id}", Static) is not None
            lv = screen.query_one(f"#payload-list-{tab_id}", ListView)
            assert len(lv.children) == 3, f"payload list does not show 3 values: {len(lv.children)}"

            client = _FakeClient(delay=0.05)
            _install_client(screen, client)

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(
                pilot,
                300,
                until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 3,
            )
            assert len(client.requests) == 3, f"expected 3 requests, got {len(client.requests)}"
            assert {r.path for r in client.requests} == {"/?id=1", "/?id=2", "/?id=3"}

            table = _table(screen, tab_id)
            await _settle(pilot, 100, until=lambda: table.row_count == 3)
            assert table.row_count == 3, f"results table has {table.row_count} rows"
            rows = [tuple(str(c) for c in table.get_row_at(i)) for i in range(table.row_count)]
            by_number = {row[0]: row for row in rows}
            assert set(by_number) == {"1", "2", "3"}, f"request numbers: {rows}"
            assert {row[1] for row in rows} == {"1", "2", "3"}, f"payload column: {rows}"
            assert all(row[2] == "200" for row in rows), f"status column: {rows}"
            assert by_number["3"][1] == "3" and by_number["3"][2] == "200", f"row 3: {by_number['3']}"

            progress = screen.query_one(f"#progress-label-{tab_id}", Static)
            assert _render_text(progress) == "3/3", f"progress label: {_render_text(progress)!r}"
            gauge = screen.query_one(f"#attack-progress-{tab_id}", GaugeBar)
            assert gauge.progress == 3 and gauge.total == 3, "progress gauge did not reach 100%"

            # Click the row of request 3: its detail panes show payload 3 and the 200 response.
            row_index = next(i for i, row in enumerate(rows) if row[0] == "3")
            await pilot.click(f"#results-table-{tab_id}", offset=(4, row_index + 1))
            await _settle(pilot, 120, until=lambda: tab.current_result is not None)
            assert tab.current_result is not None, "clicking row 3 did not select a result"
            assert tab.current_result.payload_values == ["3"]
            detail_req = screen.query_one(f"#detail-request-{tab_id}")
            detail_resp = screen.query_one(f"#detail-response-{tab_id}")
            await _settle(pilot, 80, until=lambda: "id=3" in detail_req.get_text())
            assert "id=3" in detail_req.get_text(), f"detail request: {detail_req.get_text()!r}"
            assert "200" in detail_resp.get_text(), f"detail response: {detail_resp.get_text()!r}"
            assert app._exception is None

    async def test_pause_resume_hotkey_and_stop_keeps_rows(self) -> None:
        """S9: 20 payloads — Ctrl+P pauses (no new rows), Ctrl+P resumes, Stop keeps rows and status."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 1, 41)
            assert len(list(tab.payload_sources[0])) == 40

            client = _FakeClient(delay=0.4)
            _install_client(screen, client)
            table = _table(screen, tab_id)
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
            assert tab.running is True
            assert start_btn.label == "▮▮ Pause", f"running attack label: {start_btn.label!r}"
            assert "Attack started" in " ".join(_toast_texts(app))

            # Focus a result row (screen-level hotkeys need focus inside the screen).
            await pilot.click(f"#results-table-{tab_id}", offset=(4, 1))
            await pilot.pause()
            await pilot.press("ctrl+p")
            await _settle(pilot, 100, until=lambda: tab.paused is True)
            assert tab.paused is True, "ctrl+p did not pause the attack"
            assert start_btn.label == "▶▶ Resume", f"paused label: {start_btn.label!r}"
            # Let the in-flight requests of the paused workers drain, then no new rows may appear.
            await pilot.pause(0.8)
            paused_rows = table.row_count
            await pilot.pause(0.7)
            assert table.row_count == paused_rows, f"rows grew while paused: {paused_rows} → {table.row_count}"
            assert paused_rows < 40, f"the attack finished before Pause could stop it ({paused_rows} rows)"

            await pilot.press("ctrl+p")
            await _settle(pilot, 100, until=lambda: tab.paused is False)
            assert tab.paused is False
            assert start_btn.label == "▮▮ Pause", f"resumed label: {start_btn.label!r}"
            await _settle(pilot, 120, until=lambda: table.row_count > paused_rows, delay=0.05)
            assert table.row_count > paused_rows, "rows did not continue after Resume"

            stop_btn = screen.query_one(f"#btn-tab-stop-{tab_id}", ToolbarButton)
            assert stop_btn.disabled is False, "Stop is disabled while the attack runs"
            await pilot.click(f"#btn-tab-stop-{tab_id}")
            await _settle(pilot, 100, until=lambda: not tab.running)
            await pilot.pause(0.5)
            assert tab.running is False, "Stop did not stop the attack"
            assert tab.paused is False
            assert start_btn.label == "▶ Start", f"stopped label: {start_btn.label!r}"
            assert stop_btn.disabled is True, "Stop is still enabled after stopping"
            assert "Attack stopped" in " ".join(_toast_texts(app, "warning")), "no Attack stopped toast"

            done = len(tab.all_results)
            assert 0 < done < 40, f"stopped attack kept {done} results (expected partial)"
            assert table.row_count == done, f"table shows {table.row_count} rows, state has {done}"
            progress = screen.query_one(f"#progress-label-{tab_id}", Static)
            assert _render_text(progress) == f"{done}/40", f"progress after stop: {_render_text(progress)!r}"
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-PAUSE-BUTTON: clicking the tab's Pause-labelled button "
        "(#btn-tab-start, data_action='start') calls _header_start_or_resume -> action_start_attack, "
        "which is a no-op while the attack is running; only Ctrl+P pauses",
    )
    async def test_click_pause_button_pauses_the_attack(self) -> None:
        """S9/M4: clicking ▮▮ Pause must pause the running attack and flip the label to Resume."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            await _set_template(screen, pilot, tab_id, TEMPLATE)
            await _generate_numeric(app, pilot, screen, tab_id, 1, 21)
            _install_client(screen, _FakeClient(delay=0.25))
            table = _table(screen, tab_id)
            start_btn = screen.query_one(f"#btn-tab-start-{tab_id}", ToolbarButton)

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(pilot, 300, until=lambda: tab.running and table.row_count >= 1)
            assert start_btn.label == "▮▮ Pause"

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await pilot.pause()
            assert tab.paused is True, (
                f"clicking the Pause button did not pause the attack (paused={tab.paused}, label={start_btn.label!r})"
            )
            assert start_btn.label == "▶▶ Resume", f"paused attack shows {start_btn.label!r}"
            assert app._exception is None

    async def test_smart_button_is_disabled_and_click_is_a_noop_when_ai_off(self, monkeypatch) -> None:
        """S11: AI off → Smart is visible, disabled with the Settings hint; click opens nothing."""
        from pentool.core.license import LicenseInfo

        monkeypatch.setattr(
            "pentool.core.license.get_session_license",
            lambda: LicenseInfo(valid=True, plan="pro", features=["payloads_pro"]),
        )
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            assert app._cfg.ai_enabled is False
            button = screen.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
            assert button.display is True, "Smart button must stay visible when AI is off"
            assert button.disabled is True, "Smart button must be disabled when AI is off"
            assert "Settings" in button.tooltip and "AI" in button.tooltip, (
                f"AI-off tooltip does not point to Settings → AI: {button.tooltip!r}"
            )

            await pilot.click(button)
            await pilot.pause(0.2)
            assert _modal(app, SmartPayloadsDialog) is None, "clicking a disabled Smart opened a dialog"
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-AI-SYNC: IntruderScreen._sync_ai_ui iterates the legacy empty "
        "self._tabs list instead of the tab panel states, so toggling AI in Settings never "
        "updates the Smart button on a mounted Intruder screen (it stays disabled with the "
        "AI-off tooltip; only a tab remount applies the current mode)",
    )
    async def test_enabling_ai_in_settings_activates_smart_and_opens_dialog(self, monkeypatch) -> None:
        """S11: Settings → AI switch on → Smart becomes active and its click opens the dialog."""
        from pentool.core.license import LicenseInfo

        monkeypatch.setattr(
            "pentool.core.license.get_session_license",
            lambda: LicenseInfo(valid=True, plan="pro", features=["payloads_pro"]),
        )
        reset_event_bus()
        app = PentoolApp()
        app._cfg.save = lambda: None  # in-memory config only; the e2e Config has no file
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            button = screen.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
            assert button.disabled is True

            await pilot.press("ctrl+comma")
            settings = None
            for _ in range(150):
                await pilot.pause()
                hits = app.query(SettingsScreen)
                if hits and hits.first().query("#settings-tabs"):
                    settings = hits.first()
                    break
            assert settings is not None, "Settings screen did not open via ctrl+comma"
            from textual.widgets import TabbedContent

            tabs = settings.query_one("#settings-tabs", TabbedContent)
            await pilot.click(tabs.get_tab("tab-ai"))
            switch = settings.query_one("#set-ai-enabled", Switch)
            await _settle(pilot, 100, until=lambda: switch.region.width > 0)
            assert switch.region.width > 0, "AI settings tab did not open"
            assert switch.value is False, "AI switch should start off in the isolated config"

            await pilot.click(switch)
            await _settle(pilot, 150, until=lambda: app._cfg.ai_enabled is True and switch.value is True)
            assert app._cfg.ai_enabled is True, "clicking #set-ai-enabled did not enable AI"

            await pilot.press("I")
            await _settle(
                pilot,
                60,
                until=lambda: (
                    bool(app.query(IntruderScreen))
                    and not app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton).disabled
                ),
            )
            button = app.query_one(f"#btn-payload-smart-{tab_id}", ToolbarButton)
            assert button.display is True
            assert button.disabled is False, f"Smart stayed disabled after enabling AI: {button.tooltip!r}"
            assert "AI" in button.tooltip or "🧠" in button.tooltip, f"enabled tooltip: {button.tooltip!r}"

            await pilot.click(button)
            await _settle(pilot, 120, until=lambda: _modal(app, SmartPayloadsDialog) is not None)
            dialog = _modal(app, SmartPayloadsDialog)
            assert dialog is not None, "clicking the active Smart button did not open the Smart Payloads dialog"
            await pilot.press("escape")
            await _settle(pilot, 80, until=lambda: _modal(app, SmartPayloadsDialog) is None)
            assert app._exception is None

    async def test_start_without_markers_warns_and_does_not_run(self) -> None:
        """Clicking Start on the default marker-less template warns and starts nothing."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._active_tab
            assert tab is not None
            assert "§" not in screen._template_editor(tab).content_widget.text

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(pilot, 100, until=lambda: bool(_toast_texts(app, "warning")))
            assert tab.running is False, "an attack started without §§ markers"
            assert tab.attack is None
            assert "No §§ markers" in " ".join(_toast_texts(app, "warning")), _toast_texts(app)
            assert app._exception is None
