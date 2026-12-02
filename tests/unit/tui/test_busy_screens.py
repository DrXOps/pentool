"""A screen with work in flight is not unmounted by a module switch.

Owner report (2026-12-02): the scanner stops when the user switches modules. The scan runs in a
worker of the Scanner screen; unmounting that screen makes Textual cancel its workers, so the
job died silently. The manager now asks the host which screens are busy and keeps them mounted.
"""

from __future__ import annotations

from typing import Any

import pytest

from pentool.tui.screen_lifecycle import LazyScreenManager, SwitchPlan, plan_switch


class _Registry:
    """A registry that always resolves to a screen class."""

    def __call__(self, module_id: str) -> Any:
        return _Screen


class _Screen:
    def __init__(self, module_id: str) -> None:
        self.module_id = module_id


class _Host:
    def __init__(self, mounted: tuple[str, ...] = (), busy: tuple[str, ...] = ()) -> None:
        self._screens = {module: _Screen(module) for module in mounted}
        self._busy = frozenset(busy)
        self.calls: list[tuple[str, str]] = []

    def mounted_modules(self) -> frozenset[str]:
        return frozenset(self._screens)

    def get_module(self, module_id: str):
        return self._screens.get(module_id)

    async def mount_module(self, module_id: str, screen_class: type):
        self.calls.append(("mount", module_id))
        widget = screen_class(module_id)
        self._screens[module_id] = widget
        return widget

    async def unmount_module(self, module_id: str) -> None:
        self.calls.append(("unmount", module_id))
        self._screens.pop(module_id, None)

    def show_module(self, module_id: str) -> None:
        self.calls.append(("show", module_id))

    def hide_module(self, module_id: str) -> None:
        self.calls.append(("hide", module_id))

    def busy_modules(self) -> frozenset[str]:
        return self._busy


def test_plan_switch_keeps_a_busy_screen() -> None:
    plan = plan_switch("repeater", {"scanner", "repeater", "proxy"}, keep_alive={"scanner"})

    assert isinstance(plan, SwitchPlan)
    assert "scanner" not in plan.to_unmount, "a screen with a running scan was unmounted"
    assert "proxy" in plan.to_unmount


async def test_activate_does_not_unmount_the_busy_scanner() -> None:
    host = _Host(mounted=("scanner", "proxy"), busy=("scanner",))
    manager = LazyScreenManager(host, registry=_Registry())

    await manager.activate("repeater")

    assert ("unmount", "scanner") not in host.calls, "the scanner was unmounted together with its scan"
    assert ("unmount", "proxy") in host.calls
    assert manager.is_mounted("scanner"), "the scanning screen is no longer mounted"


@pytest.mark.parametrize("busy", [(), ("scanner",)])
async def test_a_calm_screen_is_still_unmounted(busy: tuple[str, ...]) -> None:
    """`busy` names a module that is not even mounted: the proxy must still go."""
    host = _Host(mounted=("proxy",), busy=busy)
    manager = LazyScreenManager(host, registry=_Registry())

    await manager.activate("repeater")

    assert ("unmount", "proxy") in host.calls
