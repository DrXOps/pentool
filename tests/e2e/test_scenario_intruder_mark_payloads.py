"""E2E scenarios S8/S12: Intruder auto-mark params, Battering Ram run and payload files.

Only the HTTP transport (fake client injected via `IntruderAPI(http_client=...)`) and
the file-dialog path (the dialog itself is driven through its real widgets) are
involved; all marking, attack and payload-list behaviour is production code.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.widgets import Input, ListView, Static

from pentool.api.intruder_api import AttackType, IntruderAPI
from pentool.core.event_bus import reset_event_bus
from pentool.tui.app import PentoolApp
from pentool.tui.dialogs.file_selector import FileSelectorDialog
from pentool.tui.dialogs.intruder_auto_mark import IntruderAutoMarkDialog
from pentool.tui.dialogs.intruder_input import InputDialog
from pentool.tui.screens.intruder.screen import IntruderScreen
from pentool.tui.widgets.toolbar_button import ToolbarButton
from pentool.utils.parser import ParsedRequest, ParsedResponse

MARK_TEMPLATE = (
    "POST /api/items?q=hello&page=1 HTTP/1.1\r\n"
    "Host: target.test\r\n"
    "Cookie: session=abc123; theme=dark\r\n"
    "Content-Type: application/json\r\n"
    "Content-Length: 34\r\n"
    "\r\n"
    '{"user":"alice","role":"guest"}'
)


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


def _editor_text(screen: IntruderScreen, tab_id: str) -> str:
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    return screen._template_editor(tab).content_widget.text


async def _mark_all_params(app, pilot, screen: IntruderScreen, tab_id: str) -> None:
    await pilot.click(f"#btn-mark-params-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        dialog = _modal(app, IntruderAutoMarkDialog)
        if dialog is not None:
            break
    assert dialog is not None, "Auto-Mark dialog did not open"
    await pilot.click(dialog.query_one("#btn-mark"))
    await _settle(pilot, 120, until=lambda: _modal(app, IntruderAutoMarkDialog) is None)
    await _settle(pilot, 100, until=lambda: "§" in _editor_text(screen, tab_id))
    assert "§" in _editor_text(screen, tab_id), "marking left the template without §§ markers"


async def _add_payloads(app, pilot, screen: IntruderScreen, tab_id: str, values: list[str]) -> None:
    await pilot.click(f"#btn-payload-add-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        dialog = _modal(app, InputDialog)
        if dialog is not None:
            break
    assert dialog is not None, "Add payload dialog did not open"
    for value in values:
        dialog.query_one("#input-value", Input).value = value
        await pilot.pause()
        await pilot.click(dialog.query_one("#btn-ok"))
        await pilot.pause()
    await pilot.click(dialog.query_one("#btn-cancel"))
    await _settle(pilot, 100, until=lambda: _modal(app, InputDialog) is None)
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    await _settle(pilot, 100, until=lambda: len(tab.payload_sources[0]) == len(values))
    assert list(tab.payload_sources[0]) == values, f"payload set: {tab.payload_sources[0]!r}"


def _install_client(screen: IntruderScreen, client: _FakeClient) -> None:
    screen._api = IntruderAPI(db_path="", http_client=client)


def _header(req: ParsedRequest, name: str) -> str:
    for key, value in req.headers.items():
        if key.lower() == name.lower():
            return str(value)
    return ""


async def _choose_file(app, pilot, tab_id: str, path: str) -> None:
    """Click the tab's Load button, drive the file dialog and confirm the typed path."""
    await pilot.click(f"#btn-payload-load-{tab_id}")
    dialog = None
    for _ in range(120):
        await pilot.pause()
        if app._exception is not None:
            raise AssertionError(f"clicking Load crashed the app: {app._exception!r}")
        dialog = _modal(app, FileSelectorDialog)
        if dialog is not None:
            break
    assert dialog is not None, "FileSelectorDialog did not open"
    dialog.query_one("#filename-input", Input).value = path
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-ok"))
    await _settle(pilot, 150, until=lambda: _modal(app, FileSelectorDialog) is None)
    assert _modal(app, FileSelectorDialog) is None, "FileSelectorDialog did not close"


def _payload_list(screen: IntruderScreen, tab_id: str) -> ListView:
    return screen.query_one(f"#payload-list-{tab_id}", ListView)


def _counter_text(screen: IntruderScreen, tab_id: str) -> str:
    return _render_text(screen.query_one(f"#payload-count-label-{tab_id}", Static))


async def _load_file(app, pilot, screen: IntruderScreen, tab_id: str, path: Path, expected: int) -> None:
    await _choose_file(app, pilot, tab_id, str(path))
    tab = screen._tc_panel.get_state(tab_id)
    assert tab is not None
    await _settle(
        pilot,
        200,
        until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) == expected,
    )
    assert len(tab.payload_sources[0]) == expected, f"loaded payloads: {list(tab.payload_sources[0])!r}"


@pytest.mark.e2e
class TestIntruderMarkPayloads:
    async def test_mark_params_wraps_query_json_cookie_and_switches_to_battering_ram(self) -> None:
        """S8: ⚙ Mark params marks query/JSON/cookie, leaves Host/Content-Length alone, flips to Battering Ram."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _set_template(screen, pilot, tab_id, MARK_TEMPLATE)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            assert tab.attack_type == AttackType.SNIPER

            await _mark_all_params(app, pilot, screen, tab_id)
            text = _editor_text(screen, tab_id)
            assert "q=§hello§" in text and "page=§1§" in text, f"query not marked: {text!r}"
            assert '"§user§": "§alice§"' in text, f"JSON keys/values not marked: {text!r}"
            assert '"§role§": "§guest§"' in text, f"JSON values not marked: {text!r}"
            assert "session=§abc123§" in text and "theme=§dark§" in text, f"cookie not marked: {text!r}"
            assert "Host: target.test" in text, f"Host header missing: {text!r}"
            assert "Content-Length: 34" in text, f"Content-Length header missing: {text!r}"
            assert "Host: §" not in text and "Content-Length: §" not in text, (
                f"Host/Content-Length must stay unmarked: {text!r}"
            )

            assert tab.attack_type == AttackType.BATTERING_RAM, (
                f"marking multiple positions did not switch to Battering Ram: {tab.attack_type}"
            )
            type_btn = screen.query_one(f"#btn-attack-type-{tab_id}", ToolbarButton)
            assert type_btn.label == "Battering Ram ▼", f"attack type button: {type_btn.label!r}"
            warnings = " ".join(_toast_texts(app, "warning"))
            assert "switched to Battering Ram" in warnings, f"no Battering Ram notice: {warnings!r}"
            assert "Marked " in " ".join(_toast_texts(app)), "no 'Marked N parameter(s)' toast"
            assert app._exception is None

    async def test_battering_ram_sends_all_payloads_at_once(self) -> None:
        """S8: Start in Battering Ram sends each payload into every marked position at once."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _set_template(screen, pilot, tab_id, MARK_TEMPLATE)
            await _mark_all_params(app, pilot, screen, tab_id)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            assert tab.attack_type == AttackType.BATTERING_RAM
            await _add_payloads(app, pilot, screen, tab_id, ["P1", "P2"])

            client = _FakeClient(delay=0.05)
            _install_client(screen, client)
            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(
                pilot,
                300,
                until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 2,
            )
            assert len(client.requests) == 2, f"expected 2 requests (one per payload), got {len(client.requests)}"
            seen: set[str] = set()
            for req in client.requests:
                payload = "P1" if "P1" in req.url else "P2"
                seen.add(payload)
                raw_body = req.body
                assert payload in req.url, f"payload {payload} missing from URL: {req.url!r}"
                assert payload in raw_body, f"payload {payload} missing from body: {raw_body!r}"
                assert payload in _header(req, "cookie"), f"payload {payload} missing from Cookie: {req.headers!r}"
                assert "§" not in f"{req.url}{req.headers}{raw_body}", "an unsubstituted marker reached the server"
                assert _header(req, "host") == "target.test", f"Host header was templated: {req.headers!r}"
            assert seen == {"P1", "P2"}
            assert sorted(r.payload_values[0] for r in tab.all_results) == ["P1", "P2"]
            progress = screen.query_one(f"#progress-label-{tab_id}", Static)
            await _settle(pilot, 100, until=lambda: _render_text(progress) == "2/2")
            assert _render_text(progress) == "2/2", f"progress label: {_render_text(progress)!r}"
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-CLEAR-BUTTON: _IntruderTabState.result_count is never updated "
        "(_on_result only appends to all_results), so _refresh_tab_actions keeps the "
        "'⌫ Clear results' (#btn-tab-clear) and Export buttons disabled after an attack; "
        "clicking Clear results does nothing and markers stay but the table is not emptied",
    )
    async def test_clear_results_button_empties_table_and_keeps_markers(self) -> None:
        """S8: Clear results empties the table and leaves the §§ markers in the template."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _set_template(screen, pilot, tab_id, MARK_TEMPLATE)
            await _mark_all_params(app, pilot, screen, tab_id)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            await _add_payloads(app, pilot, screen, tab_id, ["P1", "P2"])
            _install_client(screen, _FakeClient(delay=0.05))

            await pilot.click(f"#btn-tab-start-{tab_id}")
            await _settle(
                pilot,
                300,
                until=lambda: not tab.running and tab.attack is None and len(tab.all_results) == 2,
            )
            table = screen.query_one(f"#results-table-{tab_id}")
            await _settle(pilot, 100, until=lambda: table.row_count == 2)
            assert table.row_count == 2
            markers_before = _editor_text(screen, tab_id).count("§")

            clear_btn = screen.query_one(f"#btn-tab-clear-{tab_id}", ToolbarButton)
            assert clear_btn.disabled is False, "Clear results is disabled after an attack (result_count never updated)"
            await pilot.click(clear_btn)
            await _settle(pilot, 120, until=lambda: table.row_count == 0)
            assert table.row_count == 0, f"table still has {table.row_count} rows after Clear"
            assert _editor_text(screen, tab_id).count("§") == markers_before, "Clear removed the markers"
            assert app._exception is None

    async def test_remove_and_clear_added_payloads(self) -> None:
        """Payload list UI: Remove drops the selected row; Clear empties the set and counter."""
        reset_event_bus()
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            await _add_payloads(app, pilot, screen, tab_id, ["one", "two", "three"])
            lv = _payload_list(screen, tab_id)
            assert len(lv.children) == 3
            await _settle(pilot, 100, until=lambda: "3 line(s)" in _counter_text(screen, tab_id))
            assert "3 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)

            await pilot.click(lv.children[0])
            await _settle(pilot, 80, until=lambda: lv.index == 0)
            assert lv.index == 0, f"clicking the first payload row did not select it: {lv.index!r}"
            await pilot.click(f"#btn-payload-remove-{tab_id}")
            await _settle(pilot, 100, until=lambda: len(tab.payload_sources[0]) == 2)
            assert list(tab.payload_sources[0]) == ["two", "three"], (
                f"payloads after Remove: {tab.payload_sources[0]!r}"
            )
            assert len(lv.children) == 2
            assert "2 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)

            await pilot.click(f"#btn-payload-clear-{tab_id}")
            await _settle(pilot, 100, until=lambda: len(tab.payload_sources[0]) == 0)
            assert list(tab.payload_sources[0]) == []
            assert len(lv.children) == 0, f"Clear left {len(lv.children)} rows in the payload list"
            assert _counter_text(screen, tab_id).strip() == "", _counter_text(screen, tab_id)
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-PAYLOAD-LOAD: clicking Load (#btn-payload-load) raises "
        "TypeError: '_IntruderTabState' object is not callable (PayloadSources.pick_and_load "
        "calls the _active_tab property as a method); secondary DEFECT-INTRUDER-PAYLOAD-DEDUPE: "
        "load_payloads_from_file keeps duplicate lines, so once Load works a 10-line file with "
        "one duplicate and a blank line would load 9 entries instead of 8",
    )
    async def test_load_payload_file_drops_duplicates_and_blank_lines(self, tmp_path) -> None:
        """S12: Load a 10-line file with duplicates and a blank line → 8 unique rows and counter 8."""
        reset_event_bus()
        path = tmp_path / "payloads.txt"
        path.write_text("a\nb\nc\nd\ne\nf\ng\nh\na\n\n", encoding="utf-8")
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _choose_file(app, pilot, tab_id, str(path))
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            await _settle(pilot, 200, until=lambda: bool(tab.payload_sources) and len(tab.payload_sources[0]) > 0)
            payloads = list(tab.payload_sources[0])
            assert "" not in payloads, "the blank line was loaded as a payload"
            assert len(payloads) == 8, f"expected 8 unique payloads, got {len(payloads)}: {payloads!r}"
            assert len(set(payloads)) == len(payloads), f"duplicate payloads kept: {payloads!r}"
            lv = _payload_list(screen, tab_id)
            assert len(lv.children) == 8, f"payload list shows {len(lv.children)} rows"
            assert "8 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-PAYLOAD-LOAD: clicking Load (#btn-payload-load) raises "
        "TypeError: '_IntruderTabState' object is not callable (PayloadSources.pick_and_load "
        "calls the _active_tab property as a method), so the S12 load → Remove → Clear flow "
        "cannot start",
    )
    async def test_load_remove_and_clear_payloads(self, tmp_path) -> None:
        """S12: Load unique payloads (blank dropped) → Remove one → Clear empties the set."""
        reset_event_bus()
        path = tmp_path / "unique.txt"
        path.write_text("\n".join([f"p{i}" for i in range(1, 9)] + [""]), encoding="utf-8")
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _load_file(app, pilot, screen, tab_id, path, expected=8)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            assert list(tab.payload_sources[0]) == [f"p{i}" for i in range(1, 9)]
            lv = _payload_list(screen, tab_id)
            assert len(lv.children) == 8
            await _settle(pilot, 100, until=lambda: "8 line(s)" in _counter_text(screen, tab_id))
            assert "8 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)

            await pilot.click(lv.children[0])
            await _settle(pilot, 80, until=lambda: lv.index == 0)
            assert lv.index == 0, f"clicking the first payload row did not select it: {lv.index!r}"
            await pilot.click(f"#btn-payload-remove-{tab_id}")
            await _settle(pilot, 100, until=lambda: len(tab.payload_sources[0]) == 7)
            assert len(tab.payload_sources[0]) == 7, f"Remove left {len(tab.payload_sources[0])} payloads"
            assert len(lv.children) == 7
            assert "7 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)

            await pilot.click(f"#btn-payload-clear-{tab_id}")
            await _settle(pilot, 100, until=lambda: len(tab.payload_sources[0]) == 0)
            assert list(tab.payload_sources[0]) == []
            assert len(lv.children) == 0, f"Clear left {len(lv.children)} rows in the payload list"
            assert _counter_text(screen, tab_id).strip() == "", _counter_text(screen, tab_id)
            assert app._exception is None

    @pytest.mark.xfail(
        strict=True,
        reason="DEFECT-INTRUDER-PAYLOAD-LOAD: clicking Load (#btn-payload-load) raises "
        "TypeError: '_IntruderTabState' object is not callable (PayloadSources.pick_and_load "
        "calls the _active_tab property as a method), so a missing-file load never reaches "
        "the error notification",
    )
    async def test_load_missing_file_notifies_and_keeps_payloads(self, tmp_path) -> None:
        """S12: loading a missing file shows an error notification and leaves the list unchanged."""
        reset_event_bus()
        good = tmp_path / "unique.txt"
        good.write_text("\n".join(f"p{i}" for i in range(1, 9)) + "\n", encoding="utf-8")
        missing = tmp_path / "does-not-exist.txt"
        app = PentoolApp()
        async with app.run_test(size=(180, 48), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_intruder(pilot)
            await _load_file(app, pilot, screen, tab_id, good, expected=8)
            tab = screen._tc_panel.get_state(tab_id)
            assert tab is not None
            before = list(tab.payload_sources[0])

            await _choose_file(app, pilot, tab_id, str(missing))
            await _settle(pilot, 200, until=lambda: bool(_toast_texts(app, "error")))
            errors = " ".join(_toast_texts(app, "error"))
            assert "Failed to load payload file" in errors, f"missing error notification: {errors!r}"
            assert list(tab.payload_sources[0]) == before, "the payload list changed after a failed load"
            assert len(_payload_list(screen, tab_id).children) == 8
            assert "8 line(s)" in _counter_text(screen, tab_id), _counter_text(screen, tab_id)
            assert app._exception is None
