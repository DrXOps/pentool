"""Settings: the per-host request limit is saved into the project, not the config.

The limit is project-scoped (like the custom request header): the Network pane
must read it from the project DB, save it back there and apply it at once.
"""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Input

from pentool.core.config import Config, override_config
from pentool.core.db_schema import init_db
from pentool.services import host_limit
from pentool.tui.screens.settings.screen import SettingsScreen
from pentool.tui.widgets.nice_checkbox import NiceCheckbox as Checkbox
from pentool.utils import rate_limit


@pytest.fixture(autouse=True)
def _clean_limit():
    rate_limit.reset()
    yield
    rate_limit.reset()


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):  # noqa: ANN001
    monkeypatch.setenv("HOME", str(tmp_path))
    with override_config(Config.load(tmp_path / "config.yaml")):
        yield


class _SettingsHost(App):
    """Bare host; the screen gets the project path from `_get_db_path()`."""

    def __init__(self) -> None:
        super().__init__()
        self._cfg = None

    def compose(self) -> ComposeResult:
        yield SettingsScreen()


async def _new_project(tmp_path) -> str:  # noqa: ANN001
    path = str(tmp_path / "host-limit.db")
    await init_db(path)
    return path


def _point_screen_at_project(monkeypatch, db_path: str) -> None:  # noqa: ANN001
    """The TUI conftest sends `_get_db_path()` into the void; give the screen one."""
    monkeypatch.setattr(SettingsScreen, "_get_db_path", lambda _self: db_path)


@pytest.mark.asyncio
async def test_network_pane_saves_the_limit_to_the_project_and_applies_it(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    db_path = await _new_project(tmp_path)
    _point_screen_at_project(monkeypatch, db_path)
    app = _SettingsHost()
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        screen = app.query_one(SettingsScreen)
        screen.query_one("#set-host-rps-enabled", Checkbox).value = True
        screen.query_one("#set-host-rps", Input).value = "2.5"

        screen._save_host_limit_from_fields()
        for _ in range(30):
            await pilot.pause()
            if rate_limit.get_rate_limit() == 2.5:
                break

        stored = await host_limit.read(db_path)
        assert stored.enabled is True
        assert stored.requests_per_second == 2.5
        assert rate_limit.get_rate_limit() == 2.5, "saving the limit must apply it immediately"


@pytest.mark.asyncio
async def test_network_pane_prefills_from_the_project(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    db_path = await _new_project(tmp_path)
    await host_limit.save(db_path, host_limit.HostRateLimit(True, 7.0))
    _point_screen_at_project(monkeypatch, db_path)
    app = _SettingsHost()
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        screen = app.query_one(SettingsScreen)
        for _ in range(30):
            await pilot.pause()
            if screen.query_one("#set-host-rps", Input).value == "7":
                break
        assert screen.query_one("#set-host-rps-enabled", Checkbox).value is True
        assert screen.query_one("#set-host-rps", Input).value == "7"


@pytest.mark.asyncio
async def test_invalid_rate_is_rejected_and_nothing_is_stored(tmp_path, monkeypatch) -> None:  # noqa: ANN001
    db_path = await _new_project(tmp_path)
    _point_screen_at_project(monkeypatch, db_path)
    app = _SettingsHost()
    async with app.run_test(size=(160, 50)) as pilot:
        await pilot.pause()
        screen = app.query_one(SettingsScreen)
        screen.query_one("#set-host-rps-enabled", Checkbox).value = True
        screen.query_one("#set-host-rps", Input).value = "abc"

        screen._save_host_limit_from_fields()
        for _ in range(20):
            await pilot.pause()

        stored = await host_limit.read(db_path)
        assert stored.enabled is False
        assert rate_limit.get_rate_limit() == 0.0
