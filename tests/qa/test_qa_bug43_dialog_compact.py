"""QA regression (BUG-43): the compact-controls rule actually applies in the dialogs.

Owner report BUG-43: selects/inputs in the choice dialogs (Smart Payloads, Generate,
Checks) rendered tall/bordered. The fix added `BaseDialog .compact { border: none;
height: 1; padding: 0 1; }` to `base_dialog.tcss`, but several dialogs override
`DEFAULT_CSS` with their own `*.tcss` and therefore may never load the base rule.

Real entry point: open `SmartPayloadsDialog` through `app.push_screen(...)` (what the
Intruder toolbar button does) and read the rendered height of its `#smart-context`
`Select`. No mock of the dialog or its CSS.
"""

from __future__ import annotations

import pytest

from pentool.core.license import LicenseInfo
from pentool.tui.app import PentoolApp


@pytest.fixture(autouse=True)
def _pro_license(monkeypatch):
    import pentool.core.license

    monkeypatch.setattr(
        pentool.core.license,
        "get_session_license",
        lambda: LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
    )


@pytest.mark.asyncio
async def test_smart_payloads_dialog_controls_are_compact() -> None:
    from textual.widgets import Input, Select

    from pentool.tui.dialogs.intruder_smart_payloads import SmartPayloadsDialog

    app = PentoolApp()
    app._skip_project_guard = True
    async with app.run_test(size=(160, 45)) as pilot:
        await pilot.pause()
        app.push_screen(SmartPayloadsDialog())
        for _ in range(40):
            await pilot.pause()

        screen = app.screen
        assert isinstance(screen, SmartPayloadsDialog), f"dialog did not open: {type(screen).__name__}"
        select = screen.query_one("#smart-context", Select)
        field = screen.query_one("#smart-count", Input)
        # compact=True (Textual's own compact form) sets the -compact class, but the
        # css rule under test is what decides height; assert the rendered height.
        print(f"\nSelect height={select.size.height} width={select.size.width}")
        print(f"Input height={field.size.height} width={field.size.width}")
        assert select.size.height == 1, f"Select is {select.size.height} rows tall — the .compact rule did not apply"
        assert field.size.height == 1, f"Input is {field.size.height} rows tall — compact did not apply"
