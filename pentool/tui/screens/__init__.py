"""TUI screens package.

Screen classes are resolved on first use, not when the package is imported.
A launch mounts Dashboard only, yet this package used to import all twelve screen
modules — and with them the PRO scanner engine, `pyarrow`, `textual_fastdatatable`,
the spider and the lightpanda bridge — before the first frame was drawn. The
launch path is the one place where every imported module is paid for by the user
(and, on a `*.venv` that lives on a filesystem mounted from the host, several
times over), so the import moves to the moment the screen is actually opened.

PEP 562 `__getattr__` keeps both spellings working unchanged:

    from pentool.tui.screens import ProxyScreen      # resolved now
    pentool.tui.screens.ProxyScreen                  # resolved now

The one name that needs a resolution of its own is `SCANNER_SCREEN_AVAILABLE`:
Scanner is a PRO module, so "available" means "the import worked". It is computed
on first read and memoised, which is why callers must not read it per frame.
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import Any

__path__ = pkgutil.extend_path(__path__, __name__)

#: Public name → module that defines it.
_SCREEN_MODULES: dict[str, str] = {
    "DashboardScreen": "pentool.tui.screens.dashboard.screen",
    "ProxyScreen": "pentool.tui.screens.proxy.screen",
    "RepeaterScreen": "pentool.tui.screens.repeater.screen",
    "IntruderScreen": "pentool.tui.screens.intruder.screen",
    "TargetScreen": "pentool.tui.screens.target.screen",
    "DecoderScreen": "pentool.tui.screens.decoder.screen",
    "ComparerScreen": "pentool.tui.screens.comparer.screen",
    "SequencerScreen": "pentool.tui.screens.sequencer.screen",
    "UtilsScreen": "pentool.tui.screens.utils.screen",
    "ExtensionsScreen": "pentool.tui.screens.extensions.screen",
    "SettingsScreen": "pentool.tui.screens.settings.screen",
}

#: Scanner is a PRO module, downloaded separately into ~/.pentool/pro/
#: (see 'pentool license trial'/'activate'). On a bare pip install the import
#: fails and a placeholder screen keeps the tab readable.
_SCANNER_MODULE = "pentool.tui.screens.scanner.screen"
_SCANNER_PLACEHOLDER = "pentool.tui.screens.scanner_unavailable"

__all__ = [
    "DashboardScreen",
    "ProxyScreen",
    "RepeaterScreen",
    "IntruderScreen",
    "ScannerScreen",
    "SCANNER_SCREEN_AVAILABLE",
    "TargetScreen",
    "DecoderScreen",
    "ComparerScreen",
    "SequencerScreen",
    "ExtensionsScreen",
    "SettingsScreen",
    "UtilsScreen",
]


def _resolve_screen(name: str) -> Any:
    """Import the module that defines *name* and return the attribute."""
    module = importlib.import_module(_SCREEN_MODULES[name])
    value = getattr(module, name)
    globals()[name] = value
    return value


def _resolve_scanner() -> Any:
    """Scanner screen — the PRO one when installed, the placeholder otherwise.

    `FileNotFoundError` is part of the contract: the PRO screen reads its own
    `.tcss` next to the module, which is missing on runners that do not have the
    PRO submodule checked out.
    """
    try:
        module = importlib.import_module(_SCANNER_MODULE)
        value, available = module.ScannerScreen, True
    except (ImportError, FileNotFoundError):
        module = importlib.import_module(_SCANNER_PLACEHOLDER)
        value, available = module.ScannerUnavailableScreen, False
    globals()["ScannerScreen"] = value
    globals()["SCANNER_SCREEN_AVAILABLE"] = available
    return value


def _resolve_scanner_available() -> bool:
    _resolve_scanner()
    return bool(globals()["SCANNER_SCREEN_AVAILABLE"])


def __getattr__(name: str) -> Any:
    if name in _SCREEN_MODULES:
        return _resolve_screen(name)
    if name == "ScannerScreen":
        return _resolve_scanner()
    if name == "SCANNER_SCREEN_AVAILABLE":
        return _resolve_scanner_available()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
