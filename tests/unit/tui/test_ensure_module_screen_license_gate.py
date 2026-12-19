"""The mount path is licence-gated too: `ensure_module_screen` fails closed (ADR-6).

`_switch_to` blocks Scanner and Recon without a licence, but the "send to
Scanner" handlers and `open_recon` mount through `ensure_module_screen()` — a
path that reached `_screens.ensure()` with no check at all and so opened the
paid Scanner for a FREE user.

Pinned down here: a FREE/invalid licence and a raising licence read both make
`ensure_module_screen` return None and leave the screen unmounted; a valid PRO
licence still mounts and returns it; free modules (Target) and modules without
a `license_feature` never consult the licence.
"""

from __future__ import annotations

from unittest.mock import patch

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp

PRO = LicenseInfo(valid=True, plan="pro", features=["scanner_pro", "ai_discovery"])


class TestEnsureModuleScreenLicenseGate:
    async def test_a_raising_license_check_denies_and_does_not_mount(self) -> None:
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            with patch(
                "pentool.core.license.get_session_license",
                side_effect=RuntimeError("license file unreadable"),
            ):
                screen = await app.ensure_module_screen("scanner")
            await pilot.pause()

            assert screen is None, (
                "ensure_module_screen returned a screen although the license check raised — "
                "the mount path fails open, and a broken license file becomes a free pass"
            )
            assert not app._screens.is_mounted("scanner"), "Scanner was mounted for an unverifiable license"

    async def test_an_invalid_license_denies_and_does_not_mount(self) -> None:
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            with patch(
                "pentool.core.license.get_session_license",
                return_value=LicenseInfo(valid=False),
            ):
                screen = await app.ensure_module_screen("scanner")
            await pilot.pause()

            assert screen is None, "a FREE license must not mount the paid Scanner through ensure_module_screen"
            assert not app._screens.is_mounted("scanner"), "Scanner was mounted for a FREE user"

    async def test_a_valid_pro_license_still_mounts_and_returns_the_screen(self) -> None:
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            with patch("pentool.core.license.get_session_license", return_value=PRO):
                screen = await app.ensure_module_screen("scanner")
            await pilot.pause()

            assert screen is not None, "a valid PRO license must still mount the Scanner through ensure_module_screen"
            assert app._screens.is_mounted("scanner")

    async def test_a_free_module_does_not_consult_the_license(self) -> None:
        app = PentoolApp()
        app._skip_project_guard = True
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            with patch(
                "pentool.core.license.get_session_license",
                side_effect=AssertionError("a free module must not read the license"),
            ):
                screen = await app.ensure_module_screen("target")
            await pilot.pause()

            assert screen is not None, "Target is a free module and must mount without a license"
            assert app._screens.is_mounted("target")
