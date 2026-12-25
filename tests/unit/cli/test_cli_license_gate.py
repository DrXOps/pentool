"""The CLI/headless scanner path must respect the PRO licence."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from pentool.cli.scan_runner import ScanRunner
from pentool.core.license import LicenseInfo


def _run_runner():
    return ScanRunner(["https://example.test"]).run()


def test_free_license_refuses_scan(capsys):
    free = LicenseInfo(valid=False, plan="free", features=[])
    with patch("pentool.core.license.get_session_license", return_value=free):
        rc = _run_runner()
    assert rc == 1
    out = capsys.readouterr()
    assert "PRO" in out.err


def test_pro_license_enters_the_scan():
    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    with (
        patch("pentool.core.license.get_session_license", return_value=pro),
        patch("pentool.cli.scan_runner._import_scanner_api", side_effect=SystemExit(0)),
    ):
        with pytest.raises(SystemExit):
            _run_runner()
