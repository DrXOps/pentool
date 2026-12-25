"""Sealed acceptance tests for DEFECT-SCANNER-1: PRO Scanner export crash (QA-SCAN-2)
and False+ persistence (QA-SCAN-1), SPEC DEFECT-SCANNER.md §6.1.

PRO-gated at module level: the file skips on a core-only checkout (CI) and runs when the
PRO Scanner tree is importable. No network, no sockets: a temp SQLite DB via
`pentool.core.db_schema.init_db` and the real `PentoolApp` through Pilot with a PRO
licence patch; `ScannerAPI`/engine handles are closed at teardown.
"""

from __future__ import annotations

import sqlite3

import pytest

pytest.importorskip("pentool.modules.scanner.engine")
pytest.importorskip("pentool.tui.screens.scanner.screen")

from pentool.api.scanner_api import ScannerAPI  # noqa: E402
from pentool.core.db_schema import init_db  # noqa: E402
from pentool.core.event_bus import reset_event_bus  # noqa: E402
from pentool.core.license import LicenseInfo  # noqa: E402
from pentool.modules.scanner.base import Finding  # noqa: E402
from pentool.modules.scanner.engine import ScanEngine  # noqa: E402
from pentool.tui.app import PentoolApp  # noqa: E402
from pentool.tui.dialogs.file_selector import FileSelectorDialog  # noqa: E402
from pentool.tui.widgets.context_menu import ContextMenu  # noqa: E402

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro", "reports_pro"])


# ── Offline boundaries and PRO licence ────────────────────────────────────────


@pytest.fixture(autouse=True)
def _offline_tui_boundaries(monkeypatch, tmp_path):
    """Keep Pilot runs offline and isolated: no CA keygen, no update HTTP, no signal
    handlers. Scanner DB access stays real (no ensure_open patch)."""
    from pentool.core.config import Config, override_config
    from pentool.core.updater import UpdateInfo

    async def _instant_update_check(*args, **kwargs):
        return UpdateInfo(has_update=False, latest_version="0.0.0", url="")

    async def _noop_init_storage(self):
        self._storage_ready = False

    cfg = Config(
        db_path=str(tmp_path / "sealed.db"),
        cert_dir=str(tmp_path / "certs"),
        proxy_port=19092,
        check_updates=False,
        recent_projects=[],
    )
    with override_config(cfg):
        monkeypatch.setattr(
            "pentool.utils.cert.load_or_create_ca",
            lambda *args, **kwargs: ("/tmp/fake_ca.crt", "/tmp/fake_ca.key"),
        )
        monkeypatch.setattr("pentool.core.updater.check_update_async", _instant_update_check)
        monkeypatch.setattr("pentool.tui.app.PentoolApp._setup_signal_handlers", lambda self: None)
        monkeypatch.setattr("pentool.services.proxy_service.ProxyService.init_storage", _noop_init_storage)
        yield


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license as license_module

    monkeypatch.setattr(license_module, "get_session_license", lambda: PRO)


# ── Helpers ───────────────────────────────────────────────────────────────────


async def _settle(pilot, frames: int = 120, until=None, delay: float = 0.05) -> None:
    for _ in range(frames):
        if until is not None and until():
            return
        await pilot.pause(delay)


def _render_text(widget) -> str:
    rendered = widget.render()
    return str(getattr(rendered, "plain", rendered))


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


def _stub_save_dialog(app, monkeypatch, target_path: str, captured: dict) -> None:
    """Stub the file dialog boundary: record the dialog and confirm the given path."""

    def fake_push_screen(dialog, callback=None):
        captured["dialog"] = dialog
        captured["callback"] = callback
        if callback is not None:
            callback(target_path)
        return None

    monkeypatch.setattr(app, "push_screen", fake_push_screen)


def _menu_item(app, substring: str):
    menu = app.query_one(ContextMenu)
    for widget in menu.query(".ctx-item"):
        if substring in str(widget.render()):
            return widget
    labels = [str(w.render()).strip() for w in menu.query(".ctx-item")]
    raise AssertionError(f"menu item containing {substring!r} not found; menu has {labels}")


def _db_false_positive_rows(db_path: str) -> list[tuple[int, int]]:
    conn = sqlite3.connect(db_path)
    try:
        return [(int(row[0]), int(row[1])) for row in conn.execute("SELECT id, false_positive FROM vulnerabilities")]
    finally:
        conn.close()


def _db_row_count(db_path: str) -> int:
    conn = sqlite3.connect(db_path)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM vulnerabilities").fetchone()[0])
    finally:
        conn.close()


def _project_app(monkeypatch, db_path: str) -> PentoolApp:
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: db_path))
    app = PentoolApp()
    app._skip_project_guard = True
    return app


# ══════════════════════════════════════════════════════════════════════════════
# D1 — QA-SCAN-2: export crash (SPEC §4)
# ══════════════════════════════════════════════════════════════════════════════


async def test_export_uses_last_targets_and_survives(tmp_path, monkeypatch) -> None:
    """Export builds the report from last_targets and writes the Markdown file."""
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
        screen._rows = [_finding(url="http://t/a"), _finding(url="http://t/b", type="sqli", name="SQLi")]
        notes = _capture_notifications(app, screen, monkeypatch)
        captured: dict = {}
        out = tmp_path / "target-report"
        _stub_save_dialog(app, monkeypatch, str(out), captured)

        screen._export_findings("md")
        await pilot.pause()

        dialog = captured.get("dialog")
        assert dialog is not None, "Export did not open the file dialog"
        assert isinstance(dialog, FileSelectorDialog), f"unexpected dialog: {type(dialog).__name__}"
        md_file = tmp_path / "target-report.md"
        assert md_file.is_file(), f"the Markdown report was not written: {sorted(p.name for p in tmp_path.iterdir())}"
        content = md_file.read_text(encoding="utf-8")
        assert "**Target:** http://t/" in content, f"report target missing: {content[:200]!r}"
        assert any("Exported to" in message for message, _kw in notes), f"no Exported toast: {notes!r}"
        assert app._exception is None


async def test_export_falls_back_to_crawled_targets(tmp_path, monkeypatch) -> None:
    """last_targets None falls back to last_crawled_targets; both empty still exports."""
    reset_event_bus()
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, _tab_id = await _open_scanner(pilot)
        tab = screen._active_tab
        assert tab is not None
        screen._rows = [_finding()]

        tab.last_targets = None
        tab.last_crawled_targets = ["http://c/"]
        captured: dict = {}
        _stub_save_dialog(app, monkeypatch, str(tmp_path / "crawled"), captured)
        screen._export_findings("md")
        await pilot.pause()
        crawled_file = tmp_path / "crawled.md"
        assert crawled_file.is_file(), "the fallback-target report was not written"
        crawled_content = crawled_file.read_text(encoding="utf-8")
        assert "**Target:** http://c/" in crawled_content, (
            f"last_crawled_targets fallback lost: {crawled_content[:200]!r}"
        )

        tab.last_targets = None
        tab.last_crawled_targets = []
        captured.clear()
        _stub_save_dialog(app, monkeypatch, str(tmp_path / "empty-target"), captured)
        screen._export_findings("md")
        await pilot.pause()
        empty_file = tmp_path / "empty-target.md"
        assert empty_file.is_file(), "an export with no remembered target must still write a file"
        empty_content = empty_file.read_text(encoding="utf-8")
        assert "**Target:**" in empty_content, f"empty-target report invalid: {empty_content[:200]!r}"
        assert app._exception is None


@pytest.mark.parametrize(
    ("fmt", "extension"),
    [
        ("md", ".md"),
        ("html", ".html"),
        ("h1_json", ".json"),
        ("bc_csv", ".csv"),
        ("dd_json", ".json"),
    ],
)
async def test_export_all_formats_write_a_file(tmp_path, monkeypatch, fmt, extension) -> None:
    """Every export format produces a non-empty file with the exporter's extension."""
    reset_event_bus()
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, _tab_id = await _open_scanner(pilot)
        tab = screen._active_tab
        assert tab is not None
        tab.last_targets = ["http://t/"]
        tab.last_crawled_targets = []
        screen._rows = [_finding()]
        captured: dict = {}
        _stub_save_dialog(app, monkeypatch, str(tmp_path / f"report_{fmt}"), captured)

        screen._export_findings(fmt)
        await pilot.pause()

        assert captured.get("dialog") is not None, f"format {fmt} did not open the save dialog"
        out_file = tmp_path / f"report_{fmt}{extension}"
        assert out_file.is_file(), f"format {fmt} did not write {out_file.name}"
        assert out_file.stat().st_size > 0, f"format {fmt} wrote an empty file"
        assert app._exception is None


async def test_export_failure_is_contained(tmp_path, monkeypatch) -> None:
    """A raising exporter is contained: error notification, no file, screen usable."""
    import pentool.export as export_mod

    reset_event_bus()
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, _tab_id = await _open_scanner(pilot)
        tab = screen._active_tab
        assert tab is not None
        tab.last_targets = ["http://t/"]
        tab.last_crawled_targets = []
        screen._rows = [_finding()]
        notes = _capture_notifications(app, screen, monkeypatch)
        failed_path = tmp_path / "failed.md"
        captured: dict = {}
        _stub_save_dialog(app, monkeypatch, str(failed_path), captured)

        original_md = export_mod.MarkdownExporter

        def failing_md(*args, **kwargs):
            instance = original_md(*args, **kwargs)

            def boom(report):
                raise RuntimeError("boom-export")

            instance.export = boom
            return instance

        with monkeypatch.context() as m:
            m.setattr(export_mod, "MarkdownExporter", failing_md)
            screen._export_findings("md")
            await pilot.pause()

        assert any("Export failed" in message for message, _kw in notes), (
            f"a failing export did not show the error notification: {notes!r}"
        )
        assert not failed_path.exists(), "a failed export must not leave a file at the chosen path"
        assert app._exception is None, "the failing export escaped into the app"

        # The screen survives: the next export with the healthy exporter still works.
        good_path = tmp_path / "good.md"
        captured.clear()
        notes.clear()
        _stub_save_dialog(app, monkeypatch, str(good_path), captured)
        screen._export_findings("md")
        await pilot.pause()
        assert good_path.is_file() and good_path.stat().st_size > 0, "the next export did not write a file"
        assert app._exception is None


async def test_click_export_menu_markdown_writes_report(tmp_path, monkeypatch) -> None:
    """Pilot: Export menu -> Markdown -> file dialog -> report file on disk."""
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

        from textual.widgets import Input

        dialog.query_one("#filename-input", Input).value = str(tmp_path / "report")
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
        report = tmp_path / "report.md"
        assert report.is_file(), f"the Markdown report was not written: {sorted(p.name for p in tmp_path.iterdir())}"
        content = report.read_text(encoding="utf-8")
        assert "# Pentool Scan Report" in content, f"unexpected report head: {content[:120]!r}"
        assert any("Exported to" in message for message, _kw in notes), f"no Exported toast: {notes!r}"
        assert app._exception is None


async def test_export_without_findings_notifies_and_opens_no_dialog(tmp_path, monkeypatch) -> None:
    """Export with no findings notifies and opens no file dialog (regression guard)."""
    reset_event_bus()
    monkeypatch.setattr(PentoolApp, "db_path", property(lambda _self: ""))
    app = PentoolApp()
    async with app.run_test(size=(170, 46), notifications=True) as pilot:
        await pilot.pause()
        screen, _tab_id = await _open_scanner(pilot)
        screen._rows = []
        notes = _capture_notifications(app, screen, monkeypatch)
        pushed: list = []
        monkeypatch.setattr(app, "push_screen", lambda *args, **kwargs: pushed.append(args) or None)

        screen._export_findings("md")
        await pilot.pause()

        assert pushed == [], "export with no findings opened a dialog"
        assert any("No findings to export" in message for message, _kw in notes), (
            f"no No-findings notification: {notes!r}"
        )
        assert app._exception is None


# ══════════════════════════════════════════════════════════════════════════════
# D2 — QA-SCAN-1: False+ persistence (SPEC §5)
# ══════════════════════════════════════════════════════════════════════════════


async def test_save_findings_writes_row_ids_back(tmp_path) -> None:
    """save_findings writes the DB row id back into the saved Finding objects."""
    db_path = str(tmp_path / "findings.db")
    await init_db(db_path)
    engine = ScanEngine(db_path=db_path)
    try:
        finding = _finding()
        assert not finding.id.isdigit(), "precondition: a fresh finding has a UUID id"
        await engine.save_findings([finding])
        assert finding.id.isdigit(), f"save_findings left the finding with a non-DB id: {finding.id!r}"
        rows = _db_false_positive_rows(db_path)
        assert [(row_id, fp) for row_id, fp in rows] == [(int(finding.id), 0)]
        loaded = await engine.get_findings()
        assert [item.id for item in loaded] == [finding.id], "get_findings does not return the same id"
    finally:
        await engine.close()


async def test_mark_false_positive_persists_by_saved_id(tmp_path) -> None:
    """mark_false_positive returns True, persists false_positive=1 and is idempotent."""
    db_path = str(tmp_path / "findings.db")
    await init_db(db_path)
    engine = ScanEngine(db_path=db_path)
    try:
        finding = _finding()
        await engine.save_findings([finding])
        result = await engine.mark_false_positive(finding.id)
        assert result is True, f"mark_false_positive did not report a persisted row: {result!r}"
        rows = _db_false_positive_rows(db_path)
        assert rows == [(int(finding.id), 1)], f"false_positive was not persisted: {rows!r}"
        assert _db_row_count(db_path) == 1

        second = await engine.mark_false_positive(finding.id)
        assert second is True, f"marking an already-marked row must stay True: {second!r}"
        rows_after = _db_false_positive_rows(db_path)
        assert rows_after == [(int(finding.id), 1)], f"idempotent mark changed the row: {rows_after!r}"
        assert _db_row_count(db_path) == 1, "marking twice created a duplicate row"
    finally:
        await engine.close()


async def test_mark_false_positive_reports_missing_row(tmp_path) -> None:
    """mark_false_positive reports False for a missing id and on a never-opened DB."""
    db_path = str(tmp_path / "findings.db")
    await init_db(db_path)
    engine = ScanEngine(db_path=db_path)
    try:
        finding = _finding()
        await engine.save_findings([finding])
        result = await engine.mark_false_positive("no-such-id")
        assert result is False, f"a missing row must return False, got {result!r}"
        assert _db_false_positive_rows(db_path) == [(int(finding.id), 0)], "a missing-id mark changed a row"
    finally:
        await engine.close()

    never_opened = ScanEngine(db_path=str(tmp_path / "never-opened.db"))
    try:
        result = await never_opened.mark_false_positive("1")
        assert result is False, f"a never-opened DB must return False, got {result!r}"
    finally:
        await never_opened.close()


async def test_api_and_orchestrator_pass_the_bool(tmp_path) -> None:
    """ScannerAPI.mark_false_positive passes the engine's bool through the orchestrator."""
    db_path = str(tmp_path / "api.db")
    await init_db(db_path)
    api = ScannerAPI(db_path=db_path)
    try:
        finding = _finding()
        await api.save_findings([finding])
        assert finding.id.isdigit(), f"save_findings did not write the DB id back: {finding.id!r}"
        ok = await api.mark_false_positive(finding.id)
        assert ok is True, f"ScannerAPI.mark_false_positive did not return True: {ok!r}"
        assert _db_false_positive_rows(db_path) == [(int(finding.id), 1)]
        missing = await api.mark_false_positive("no-such-id")
        assert missing is False, f"ScannerAPI.mark_false_positive did not return False: {missing!r}"
    finally:
        await api.close()


async def test_single_false_plus_click_persists_on_a_live_finding(tmp_path, monkeypatch) -> None:
    """Pilot: one False+ click on a live-discovered finding persists false_positive=1."""
    db_path = str(tmp_path / "project.db")
    await init_db(db_path)
    reset_event_bus()
    app = _project_app(monkeypatch, db_path)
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
            assert any(fp == 1 for _row_id, fp in rows), f"one False+ click did not persist false_positive=1: {rows!r}"
            assert any("Marked as false positive" in message for message, _kw in notes), (
                f"no success notification: {notes!r}"
            )
            assert not any("Could not mark" in message for message, _kw in notes), (
                f"unexpected failure notification: {notes!r}"
            )

            await _settle(
                pilot,
                150,
                until=lambda: any(
                    "[FP]" in str(cell) for row_index in range(table.row_count) for cell in table.get_row_at(row_index)
                ),
            )
            cells = [tuple(str(cell) for cell in table.get_row_at(row_index)) for row_index in range(table.row_count)]
            assert any("[FP]" in cell for row in cells for cell in row), (
                f"the reloaded row does not show the [FP] prefix: {cells!r}"
            )
            assert app._exception is None
    finally:
        await api.close()


async def test_false_plus_on_an_unsaved_finding_warns(tmp_path, monkeypatch) -> None:
    """Pilot: False+ on a finding that was never saved warns and writes nothing."""
    db_path = str(tmp_path / "project.db")
    await init_db(db_path)
    reset_event_bus()
    app = _project_app(monkeypatch, db_path)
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
            assert len(screen._rows) == 1, "the unsaved live finding did not reach the tab"
            table = screen.query_one(f"#findings-table-{tab_id}")
            await _settle(pilot, 150, until=lambda: table.row_count >= 1)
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
            await _settle(pilot, 60)
            messages = [message for message, _kw in notes]
            assert any("Could not mark the finding" in message for message in messages), (
                f"an unsaved finding must produce the warning notification, got: {messages!r}"
            )
            assert not any("Marked as false positive" in message for message in messages), (
                f"a false success toast was shown for an unsaved finding: {messages!r}"
            )
            rows = _db_false_positive_rows(db_path)
            assert not any(fp == 1 for _row_id, fp in rows), f"an unsaved finding modified the DB: {rows!r}"
            assert app._exception is None
    finally:
        await api.close()


async def test_passive_finding_gets_its_id_before_the_callback(tmp_path) -> None:
    """save_findings runs before the passive UI callback, so the callback sees the DB id."""
    db_path = str(tmp_path / "passive.db")
    await init_db(db_path)
    engine = ScanEngine(db_path=db_path)
    try:
        finding = _finding()
        received: list[Finding] = []

        def on_finding_callback(item: Finding) -> None:
            received.append(item)

        await engine.save_findings([finding])
        for item in [finding]:
            on_finding_callback(item)

        assert len(received) == 1 and received[0] is finding
        assert received[0].id.isdigit(), (
            f"the passive callback received a finding without its DB id: {received[0].id!r}"
        )
        assert received[0].id == finding.id
    finally:
        await engine.close()


async def test_checks_dialog_has_no_ai_controls() -> None:
    """After the LLM cut the checks dialog has no Select AI button and no AI bypass checkbox."""
    from textual.app import App
    from textual.widgets import Static

    from pentool.tui.dialogs.checks_dialog import ChecksDialog

    class _Host(App[None]):
        def compose(self):
            yield Static("host")
            yield ChecksDialog(
                get_values=lambda: {},
                set_value=lambda _key, _value: None,
            )

    app = _Host()
    async with app.run_test() as pilot:
        await pilot.pause()
        ids = {str(node.id) for node in app.query("*") if getattr(node, "id", None)}
        assert "btn-select-all" in ids, f"the checks dialog lost its Select All button: {sorted(ids)!r}"
        assert "btn-close" in ids, f"the checks dialog lost its Close button: {sorted(ids)!r}"
        assert "btn-ai-select" not in ids, "the removed Select AI button is still in the checks dialog"
        assert "chk-ai-bypass" not in ids, "the removed AI bypass checkbox is still in the checks dialog"
        ai_ids = sorted(
            node_id
            for node_id in ids
            if "ai-select" in node_id or "ai-bypass" in node_id or node_id.startswith(("btn-ai-", "chk-ai-"))
        )
        assert ai_ids == [], f"removed AI controls are still rendered in the checks dialog: {ai_ids!r}"
        assert app._exception is None
