"""Screen registry — maps module_id -> widget class.

Centralises the module-to-screen mapping previously hardcoded as `_SCREEN_MAP`
in the app (Stage 5.1, screen_registry domain). Keeps the App class thin and
gives a single place to look up "which screen does module X open".

**The mapping is lazy.** It used to be a plain `dict` built from twelve
module-level imports, which put every screen — and everything those screens
import (widgets, mixins, dialogs, the PRO scanner engine, `pyarrow`) — on the
launch path, although a launch mounts Dashboard and nothing else. The value is
now the *import path* of the class, and the class is imported when the app asks
for it. `SCREEN_MAP` still behaves like the dict it used to be (`[]`, `in`,
`keys/values/items`, `get`), so callers and tests did not have to change; only
membership is import-free.

The PRO Recon screen cannot be a path to import blindly: importing it at module
level created the cycle app → registry → recon → app, where the `ImportError`
was swallowed and Recon opened as an empty window (diagnosis 2026-11-17). It is
therefore marked optional — a failed import returns None and writes the reason
to the log, exactly as `_load_recon_screen()` did.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator, Mapping

from pentool.core.logging import get_logger

logger = get_logger(__name__)

#: module_id -> (module that defines the screen, class name, optional?)
_SCREENS: dict[str, tuple[str, str, bool]] = {
    "dashboard": ("pentool.tui.screens.dashboard.screen", "DashboardScreen", False),
    "proxy": ("pentool.tui.screens.proxy.screen", "ProxyScreen", False),
    "repeater": ("pentool.tui.screens.repeater.screen", "RepeaterScreen", False),
    "intruder": ("pentool.tui.screens.intruder.screen", "IntruderScreen", False),
    # Scanner is looked up through the screens package: it is the place that
    # knows a PRO ScannerScreen from the `ScannerUnavailableScreen` placeholder
    # used when the PRO submodule is not installed.
    "scanner": ("pentool.tui.screens", "ScannerScreen", False),
    "target": ("pentool.tui.screens.target.screen", "TargetScreen", False),
    # Decoder / Comparer / Sequencer are sub-tabs of one module now.
    "utils": ("pentool.tui.screens.utils.screen", "UtilsScreen", False),
    "extensions": ("pentool.tui.screens.extensions.screen", "ExtensionsScreen", False),
    "collab": ("pentool.tui.screens.collab.screen", "CollabScreen", False),
    "settings": ("pentool.tui.screens.settings.screen", "SettingsScreen", False),
    # PRO submodule — present only after 'pentool license activate/trial'.
    "recon": ("pentool.tui.screens.recon.screen", "ReconScreen", True),
}

#: Resolved classes — the second read of the same module_id costs a dict lookup.
_RESOLVED: dict[str, type] = {}


def _resolve(module_id: str) -> type | None:
    """Import the screen class for *module_id*; None when an optional one is missing."""
    if module_id in _RESOLVED:
        return _RESOLVED[module_id]
    try:
        module_name, class_name, optional = _SCREENS[module_id]
    except KeyError:
        return None
    try:
        screen_class = getattr(importlib.import_module(module_name), class_name)
    except (ImportError, ModuleNotFoundError, AttributeError):
        if not optional:
            # A core screen that no longer imports is not "an unavailable module":
            # the app cannot open that tab at all. Raising keeps the traceback
            # attached to the real cause instead of hiding it behind a None.
            raise
        logger.warning(
            "screen_registry: PRO-экран %s недоступен (PRO не установлен или устарел)",
            module_id,
            exc_info=True,
        )
        return None
    _RESOLVED[module_id] = screen_class
    logger.debug("screen_registry: %s -> %s", module_id, class_name)
    return screen_class


class _LazyScreenMap(Mapping[str, type]):
    """Read-only `dict`-like view over `_SCREENS` that imports a screen on demand."""

    def __getitem__(self, module_id: str) -> type:
        if module_id not in _SCREENS:
            raise KeyError(module_id)
        screen_class = _resolve(module_id)
        if screen_class is None:
            # Registered but unavailable (PRO not installed). Keys stay honest:
            # `in` says "this module exists", `[]` says "it cannot be opened".
            raise KeyError(module_id)
        return screen_class

    def __iter__(self) -> Iterator[str]:
        return iter(_SCREENS)

    def __len__(self) -> int:
        return len(_SCREENS)

    def __contains__(self, module_id: object) -> bool:
        """Import-free on purpose: membership answers "is it a module", not "can it load"."""
        return module_id in _SCREENS

    def items(self) -> Iterator[tuple[str, type]]:  # type: ignore[override]
        """Registered screens that can actually load.

        The inherited view would raise `KeyError` for an optional entry that is not
        installed (PRO Recon on a bare `pip install`): `Mapping.items()` walks the
        keys and reads each one. Iterating the mapping is how callers ask "what can
        be opened", so an unavailable module is skipped, not fatal — the same rule
        `get_screen_class()` follows.
        """
        for module_id in _SCREENS:
            screen_class = _resolve(module_id)
            if screen_class is not None:
                yield module_id, screen_class

    def values(self) -> Iterator[type]:  # type: ignore[override]
        for module_id in _SCREENS:
            screen_class = _resolve(module_id)
            if screen_class is not None:
                yield screen_class


# Mapping module_id → widget class
SCREEN_MAP: Mapping[str, type] = _LazyScreenMap()


def get_screen_class(module_id: str) -> type | None:
    """Return the screen class for a module_id, or None if unknown/unavailable."""
    return SCREEN_MAP.get(module_id)
