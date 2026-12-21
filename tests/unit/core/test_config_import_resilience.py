"""Import-time resilience: an unwritable home config dir must not crash the import.

QA evidence: on Windows `~/.config` exists but is not writable, and the module-level
`LOGS_DIR.mkdir(...)` raised PermissionError at import, taking the whole TUI down.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pentool.core.config as config_module


def test_import_tolerates_permission_error_on_mkdir(monkeypatch) -> None:
    def _deny(self, *args, **kwargs):
        raise PermissionError(5, "Access is denied", str(self))

    with monkeypatch.context() as m:
        m.setattr(Path, "mkdir", _deny)
        reloaded = importlib.reload(config_module)
        assert reloaded.DEFAULT_CONFIG_DIR.name == "pentool"
        assert reloaded.DEFAULT_CONFIG_PATH == reloaded.DEFAULT_CONFIG_DIR / "config.yaml"
    # Restore the module to its real, working state for the rest of the session.
    importlib.reload(config_module)
