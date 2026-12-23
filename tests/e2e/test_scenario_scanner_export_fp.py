"""E2E scenarios B7: PRO Scanner export (QA-SCAN-2) and False+ persistence (QA-SCAN-1).

PRO-gated at module level: the file skips on a core-only checkout and runs when the
PRO Scanner tree is importable. The real `PentoolApp` is driven through Textual Pilot
with the PRO licence patched; a temp SQLite project DB is used for the False+ flow.
"""

from __future__ import annotations

import sqlite3

import pytest
from textual.widgets import Input

pytest.importorskip("pentool.modules.scanner.engine")
pytest.importorskip("pentool.tui.screens.scanner.screen")

from pentool.api.scanner_api import ScannerAPI  # noqa: E402
from pentool.modules.scanner.base import Finding  # noqa: E402
from pentool.modules.scanner.engine import ScanEngine  # noqa: E402

from pentool.core.db_schema import init_db  # noqa: E402
from pentool.core.event_bus import reset_event_bus  # noqa: E402
from pentool.core.license import LicenseInfo  # noqa: E402
from pentool.tui.app import PentoolApp  # noqa: E402
from pentool.tui.dialogs.file_selector import FileSelectorDialog  # noqa: E402
from pentool.tui.widgets.context_menu import ContextMenu  # noqa: E402

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro", "reports_pro"])


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license as license_module

    monkeypatch.setattr(license_module, "get_session_license", lambda: PRO)


async def _settle(pilot, frames: int = 120, until=None, delay: float = 0.05) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause(delay)


async def _open_scanner(pilot):
    app = pilot.app
    app._skip_project_guard = True
    await pilot.pause()
    await pilot.press("S")
    screen = None
    for _ in range(200):
        await pilot.pause()
        candidate = app.module_screen("scanner")
        if candidate is not None and getattr(candidate, "_active_tab_id", None) is not None:
            screen = candidate
            break
    assert screen is not None, "ScannerScreen did not open via the S hotkey"
    tab_id = screen._active_tab_id
    for _ in range(200):
        await pilot.pause()
        if (
            screen.query(f"#findings-table-{tab_id}")
            and screen.query(f"#scn-act-export-{tab_id}")
            and screen.query(f"#scn-act-fp-{tab_id}")
        ):
            break
    assert screen.query(f"#findings-table-{tab_id}"), "the findings table did not mount"
    assert screen.query(f"#scn-act-export-{tab_id}"), "the Export action did not mount"
    assert screen.query(f"#scn-act-fp-{tab_id}"), "the False+ action did not mount"
    return screen, tab_id


def _finding(**overrides) -> Finding:
    fields = {
        "type": "xss",
        "name": "Reflected XSS",
        "url": "http://t/",
        "severity": "high",
    }
    fields.update(overrides)
    return Finding(**fields)


def _capture_notifications(app, screen, monkeypatch) -> list[tuple[str, dict]]:
    """Record every user-visible notification (app.notify and screen.notify_user)."""
    notes: list[tuple[str, dict]] = []
    original_app_notify = app.notify

    def app_notify_spy(message, *args, **kwargs):
        notes.append((str(message), dict(kwargs)))
        return original_app_notify(message, *args, **kwargs)

    monkeypatch.setattr(app, "notify", app_notify_spy)
    if hasattr(screen, "notify_user"):
        original_user_notify = screen.notify_user

        def user_notify_spy(message, **kwargs):
            notes.append((str(message), dict(kwargs)))
            return original_user_notify(message, **kwargs)

        monkeypatch.setattr(screen, "notify_user", user_notify_spy)
    return notes


def _menu_item(app, substring: str):
    menu = app.query_one(ContextMenu)
    for widget in menu.query(".ctx-item"):
        if substring in str(widget.render()):
            return widget
    labels = [str(w.render()).strip() for w in menu.query(".ctx-item")]
    raise AssertionError(f"menu item containing {substring!r} not found; menu has {labels}")


async def _export_markdown_via_ui(app, pilot, tab_id: str, path) -> None:
    """Click Export → Markdown, drive the save dialog and wait until it closes."""
    await pilot.click(f"#scn-act-export-{tab_id}")
    await _settle(pilot, 120, until=lambda: bool(app.query(ContextMenu)))
    assert app.query(ContextMenu), "clicking Export did not open the export menu"
    await pilot.click(_menu_item(app, "Markdown"))

    dialog = None
    for _ in range(150):
        await pilot.pause()
        if app._exception is not None:
            raise AssertionError(f"choosing the Markdown export crashed the app: {app._exception!r}")
        candidate = next((s for s in app.screen_stack if isinstance(s, FileSelectorDialog)), None)
        if candidate is not None:
            dialog = candidate
            break
    assert dialog is not None, "the file dialog did not open after choosing Markdown"

    dialog.query_one("#filename-input", Input).value = str(path)
    await pilot.pause()
    await pilot.click(dialog.query_one("#btn-ok"))
    await _settle(
        pilot,
        150,
        until=lambda: next((s for s in app.screen_stack if isinstance(s, FileSelectorDialog)), None) is None,
    )
    assert next((s for s in app.screen_stack if isinstance(s, FileSelectorDialog)), None) is None, (
        "the file dialog did not close"
    )


def _db_false_positive_rows(db_path: str) -> list[tuple[int, int]]:
    conn = sqlite3.connect(db_path)
    try:
        return [(int(row[0]), int(row[1])) for row in conn.execute("SELECT id, false_positive FROM vulnerabilities")]
    finally:
        conn.close()


def _project_app(monkeypatch, db_path: str) -> PentoolApp:
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: db_path))
    app = PentoolApp()
    app._skip_project_guard = True
    return app


@pytest.mark.e2e
class TestScannerExportAndFalsePositive:
    async def test_export_markdown_writes_a_report_file(self, tmp_path, monkeypatch) -> None:
        """Export → Markdown opens the save dialog and writes the report with the target."""
        reset_event_bus()
        monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_scanner(pilot)
            tab = screen._active_tab
            assert tab is not None
            tab.last_targets = ["http://t/"]
            tab.last_crawled_targets = []
            screen._rows = [
                _finding(url="http://t/a"),
                _finding(type="sqli", name="SQLi", url="http://t/b"),
            ]
            notes = _capture_notifications(app, screen, monkeypatch)

            await _export_markdown_via_ui(app, pilot, tab_id, tmp_path / "report")

            report = tmp_path / "report.md"
            assert report.is_file(), (
                f"the Markdown report was not written: {sorted(p.name for p in tmp_path.iterdir())}"
            )
            content = report.read_text(encoding="utf-8")
            assert "# Pentool Scan Report" in content, f"unexpected report head: {content[:120]!r}"
            assert "**Target:** http://t/" in content, f"report target missing: {content[:200]!r}"
            assert "xss" in content.lower() and "sqli" in content.lower(), (
                f"the findings are missing from the report: {content[:300]!r}"
            )
            assert any("Exported to" in message for message, _kw in notes), f"no Exported toast: {notes!r}"
            assert app._exception is None

    async def test_one_false_plus_click_persists(self, tmp_path, monkeypatch) -> None:
        """One False+ click on a live-discovered finding persists false_positive=1 and shows [FP]."""
        db_path = str(tmp_path / "project.db")
        await init_db(db_path)
        reset_event_bus()
        app = _project_app(monkeypatch, db_path)

        # The e2e conftest patches BaseSqliteStorage.ensure_open to a no-op to avoid
        # unclosed aiosqlite threads; this test needs the real lazy-open semantics and
        # closes the API (engine connection) in the finally block.
        async def _real_ensure_open(self) -> bool:
            if self._db is not None:
                return True
            if not self._db_path:
                return False
            await self.init_db(self._db_path)
            return True

        monkeypatch.setattr(ScanEngine, "ensure_open", _real_ensure_open)
        api = ScannerAPI(db_path=db_path)
        try:
            async with app.run_test(size=(170, 46), notifications=True) as pilot:
                await pilot.pause()
                screen, tab_id = await _open_scanner(pilot)
                tab = screen._active_tab
                assert tab is not None
                screen._scanner_api = api
                tab.scanner_api = api

                finding = _finding(scan_tab_uid=tab.tab_uid)
                screen._on_active_finding_for_tab(finding, tab_id)
                await _settle(
                    pilot,
                    150,
                    until=lambda: len(screen._rows) == 1 and screen._rows[0] is finding,
                )
                assert len(screen._rows) == 1 and screen._rows[0] is finding, "the live finding did not reach the tab"
                table = screen.query_one(f"#findings-table-{tab_id}")
                await _settle(pilot, 150, until=lambda: table.row_count >= 1)
                assert table.row_count >= 1, "the live finding is not in the findings table"

                await api.save_findings([finding])
                assert finding.id.isdigit(), f"save_findings did not write the DB row id back: {finding.id!r}"
                table.move_cursor(row=0)
                await pilot.pause()
                notes = _capture_notifications(app, screen, monkeypatch)

                await pilot.click(f"#scn-act-fp-{tab_id}")
                await _settle(
                    pilot,
                    150,
                    until=lambda: any(
                        "Marked as false positive" in message or "Could not mark" in message for message, _kw in notes
                    ),
                )
                await _settle(pilot, 80)

                rows = _db_false_positive_rows(db_path)
                assert any(fp == 1 for _row_id, fp in rows), (
                    f"one False+ click did not persist false_positive=1: {rows!r}"
                )
                messages = [message for message, _kw in notes]
                assert any("Marked as false positive" in message for message in messages), (
                    f"no success notification: {messages!r}"
                )
                assert not any("Could not mark" in message for message in messages), (
                    f"unexpected failure notification: {messages!r}"
                )

                await _settle(
                    pilot,
                    150,
                    until=lambda: any(
                        "[FP]" in str(cell)
                        for row_index in range(table.row_count)
                        for cell in table.get_row_at(row_index)
                    ),
                )
                cells = [
                    tuple(str(cell) for cell in table.get_row_at(row_index)) for row_index in range(table.row_count)
                ]
                assert any("[FP]" in cell for row in cells for cell in row), (
                    f"the reloaded row does not show the [FP] prefix: {cells!r}"
                )
                assert app._exception is None
        finally:
            await api.close()

    async def test_export_after_a_failed_export_still_works(self, tmp_path, monkeypatch) -> None:
        """A failing exporter is contained (error toast, no file) and the next export succeeds."""
        import pentool.export as export_mod

        reset_event_bus()
        monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
        app = PentoolApp()
        async with app.run_test(size=(170, 46), notifications=True) as pilot:
            await pilot.pause()
            screen, tab_id = await _open_scanner(pilot)
            tab = screen._active_tab
            assert tab is not None
            tab.last_targets = ["http://t/"]
            tab.last_crawled_targets = []
            screen._rows = [_finding()]
            notes = _capture_notifications(app, screen, monkeypatch)

            original_md = export_mod.MarkdownExporter

            def failing_md(*args, **kwargs):
                instance = original_md(*args, **kwargs)

                def boom(report):
                    raise RuntimeError("boom-export")

                instance.export = boom
                return instance

            failed_path = tmp_path / "failed.md"
            with monkeypatch.context() as m:
                m.setattr(export_mod, "MarkdownExporter", failing_md)
                await _export_markdown_via_ui(app, pilot, tab_id, failed_path)

            assert any("Export failed" in message for message, _kw in notes), (
                f"a failing export did not show the error notification: {notes!r}"
            )
            assert not failed_path.exists(), "a failed export must not leave a file at the chosen path"
            assert app._exception is None, "the failing export escaped into the app"

            notes.clear()
            good_path = tmp_path / "good"
            await _export_markdown_via_ui(app, pilot, tab_id, good_path)
            good_file = tmp_path / "good.md"
            assert good_file.is_file() and good_file.stat().st_size > 0, "the next export did not write a file"
            assert "# Pentool Scan Report" in good_file.read_text(encoding="utf-8")
            assert any("Exported to" in message for message, _kw in notes), f"no Exported toast: {notes!r}"
            assert app._exception is None
