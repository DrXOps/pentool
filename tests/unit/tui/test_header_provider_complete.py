"""Every module screen must implement the whole `HeaderProvider` protocol.

`HeaderProvider` is a runtime-checkable Protocol with three methods. A screen that defines
`header_spec` but misses one of the others is **not** a provider, and the app then treats it as
"no header at all" — every button in row 2 disappears. That is exactly how Recon lost its
Start/Stop buttons: `header_tab_selected` was missing, `isinstance(...)` was False, and the
header was hidden while the screen still described one.

The guard is class-level (no mounting, no PRO-specific construction): the protocol check
`isinstance(screen, HeaderProvider)` only looks for the attributes.
"""

from __future__ import annotations

import pytest

from pentool.tui.header import HeaderProvider
from pentool.tui.screen_registry import SCREEN_MAP

PROTOCOL_METHODS = ("header_spec", "header_action", "header_tab_selected")


def test_every_registered_module_screen_implements_the_header_protocol() -> None:
    offenders: list[str] = []
    for module_id, screen_class in SCREEN_MAP.items():
        if not hasattr(screen_class, "header_spec"):
            # A screen with no header description has no header by design (a plain list
            # screen); the protocol is only required of screens that describe one.
            continue
        missing = [name for name in PROTOCOL_METHODS if not hasattr(screen_class, name)]
        if missing:
            offenders.append(f"{module_id} ({screen_class.__name__}): missing {', '.join(missing)}")
    assert not offenders, (
        "a module screen that describes a header but is not a HeaderProvider loses its whole "
        "header row (buttons are silently hidden):\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize("module_id", sorted(SCREEN_MAP))
def test_class_level_check_matches_the_runtime_protocol(module_id: str) -> None:
    """The guard above uses `hasattr`; make sure it agrees with `isinstance` on an instance."""
    screen_class = SCREEN_MAP.get(module_id)
    if screen_class is None:
        pytest.skip(f"{module_id}: PRO screen is not installed in this checkout")
    if any(not hasattr(screen_class, name) for name in PROTOCOL_METHODS):
        pytest.skip("covered by the aggregate test")
    instance = object.__new__(screen_class)
    assert isinstance(instance, HeaderProvider), (
        f"{screen_class.__name__} has all protocol methods but isinstance(..., HeaderProvider) "
        "is False — the header would be hidden"
    )
