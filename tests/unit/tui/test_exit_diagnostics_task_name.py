"""Guards for the exit diagnostics in `PentoolApp._on_exit_app` (E2E B-3).

On the C `_asyncio.Task` (CPython 3.12 on Windows) there is no `.name` attribute —
only `get_name()` / `set_name()`. The diagnostics used `task.name`, so every quit
logged `APP: exit diagnostics failed: '_asyncio.Task' object has no attribute
'name'` and the exit reason was lost. The diagnostics must log the real task name
on this interpreter and never fail on it.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch

from textual.app import App

from pentool.tui.app import PentoolApp


class _Config:
    def remove_observer(self, cb) -> None:
        pass


def _app() -> PentoolApp:
    """An app instance without composing: exit diagnostics need no widgets."""
    app = object.__new__(PentoolApp)
    app._cfg = _Config()
    app._cfg_observer_cb = lambda *a: None
    app._is_quitting = True
    return app


async def _noop_super(self) -> None:
    return None


def test_exit_diagnostics_do_not_fail_on_c_task() -> None:
    """`_on_exit_app` must log the exit reason and not `exit diagnostics failed` (B-3)."""
    app = _app()
    fake_logger = MagicMock()
    with (
        patch("pentool.tui.app.logger", fake_logger),
        patch.object(App, "_on_exit_app", _noop_super),
    ):
        asyncio.run(PentoolApp._on_exit_app(app))

    messages = [str(call.args[0]) if call.args else "" for call in fake_logger.debug.call_args_list]
    assert not any("exit diagnostics failed" in m for m in messages), messages
    logged = [str(call.args[0]) for call in fake_logger.info.call_args_list]
    assert any("run() exiting" in m for m in logged), logged
    # The current task's real name must reach the log, not None or a failed attribute.
    exiting = next(call for call in fake_logger.info.call_args_list if "run() exiting" in str(call.args[0]))
    assert exiting.args[3] not in (None, ""), "the real task name was not logged"
