"""The scanner license gate denies, it never allows (ADR-6 / owner report 2026-12-19).

A user reported PRO without activating a trial or a key. Two paths in the PRO
scanner answered "yes" when they could not know the answer:

* `BaseCheck.is_available()` caught every exception from the license read and
  returned `True` — a broken or unreadable license cache was a free pass for
  every PRO check;
* `ScanEngine.run_passive()` never asked `is_available()` at all, so the
  passive checks (DOM XSS, security headers, info leak, sensitive data) ran
  for a FREE user as soon as a page went through the Proxy — which is a FREE
  module.

The active path (`run_active_on_requests`) already filtered on
`is_available()`; these tests pin the two that did not.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

pytest.importorskip("pentool.modules.scanner")

from pentool.modules.scanner.base import BaseCheck
from pentool.modules.scanner.engine import ScanEngine

from pentool.core.license import LicenseInfo
from pentool.utils.parser import ParsedRequest, ParsedResponse


class _ProCheck(BaseCheck):
    """A check that requires the PRO feature, like every shipped check."""

    name = "pro_probe"
    description = "probe"
    severity = "high"
    required_feature = "scanner_pro"

    async def scan(self, request, response, http_client, **kwargs):  # noqa: ANN001
        self.ran = True
        return []


def _req() -> ParsedRequest:
    return ParsedRequest(method="GET", url="http://free-user.example/", headers={}, body="")


def _resp() -> ParsedResponse:
    return ParsedResponse(status=200, reason="OK", headers={}, body="<html>ok</html>")


# ── 1. is_available() fails closed ─────────────────────────────────────────────


class TestIsAvailableFailsClosed:
    def test_returns_false_when_the_license_read_raises(self) -> None:
        """A license we could not read is not a license that grants PRO."""
        check = _ProCheck()
        with patch(
            "pentool.core.license.get_session_license",
            side_effect=RuntimeError("license file unreadable"),
        ):
            assert check.is_available() is False, (
                "is_available() failed open: an exception in the license read "
                "returned True and handed the PRO check to a FREE user"
            )

    def test_returns_false_for_a_free_license(self) -> None:
        check = _ProCheck()
        with patch(
            "pentool.core.license.get_session_license",
            return_value=LicenseInfo(valid=False, plan="free"),
        ):
            assert check.is_available() is False

    def test_returns_false_when_the_license_is_valid_but_lacks_the_feature(self) -> None:
        check = _ProCheck()
        with patch(
            "pentool.core.license.get_session_license",
            return_value=LicenseInfo(valid=True, plan="pro", features=["reports_pro"]),
        ):
            assert check.is_available() is False

    def test_returns_true_for_a_licensed_user(self) -> None:
        """Control: behaviour for a paying user is unchanged."""
        check = _ProCheck()
        with patch(
            "pentool.core.license.get_session_license",
            return_value=LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
        ):
            assert check.is_available() is True

    def test_a_check_without_a_feature_is_always_available(self) -> None:
        class _FreeCheck(BaseCheck):
            name = "free_probe"
            required_feature = ""

        with patch(
            "pentool.core.license.get_session_license",
            side_effect=RuntimeError("license file unreadable"),
        ):
            assert _FreeCheck().is_available() is True

    def test_the_failure_is_logged(self) -> None:
        """A denied check must leave a trace, not vanish silently."""
        check = _ProCheck()
        with (
            patch(
                "pentool.core.license.get_session_license",
                side_effect=RuntimeError("license file unreadable"),
            ),
            patch("pentool.modules.scanner.base.logger") as fake_logger,
        ):
            check.is_available()
        assert fake_logger.warning.called, "the fail-closed handler swallowed the cause without a log record"
        assert fake_logger.warning.call_args.kwargs.get("exc_info") is True, (
            "the log record must carry the traceback (ADR-6)"
        )


# ── 2. run_passive() honours the gate ──────────────────────────────────────────


class TestRunPassiveHonoursTheLicenseGate:
    @pytest.mark.asyncio
    async def test_passive_check_is_skipped_when_unavailable(self) -> None:
        """The reported bypass: a FREE user got passive findings."""
        engine = ScanEngine(db_path=":memory:")

        class _PassiveCheck:
            name = "passive_probe"
            passive = True
            required_feature = "scanner_pro"
            ran = False

            def is_available(self) -> bool:
                return False  # a FREE user

            async def scan(self, request, response, client):  # noqa: ANN001
                self.ran = True
                return []

        check = _PassiveCheck()
        engine.register_check(check)
        await engine.run_passive(_req(), _resp())
        assert check.ran is False, (
            "run_passive() ran a check whose is_available() is False — the "
            "passive path ignores the license gate the active path applies"
        )

    @pytest.mark.asyncio
    async def test_passive_check_denied_by_a_broken_license_read(self) -> None:
        """End to end: unreadable license → no passive findings for a FREE user."""
        from pentool.modules.scanner.checks.dom_xss import DOMXSSCheck

        engine = ScanEngine(db_path=":memory:")
        engine.register_check(DOMXSSCheck())
        resp = ParsedResponse(
            status=200,
            headers={},
            body="<script>eval(location.hash.substring(1))</script>",
        )
        with patch(
            "pentool.core.license.get_session_license",
            side_effect=RuntimeError("license file unreadable"),
        ):
            findings = await engine.run_passive(_req(), resp)
        assert findings == [], "a broken license read produced passive PRO findings"

    @pytest.mark.asyncio
    async def test_passive_check_runs_for_a_licensed_user(self) -> None:
        """Control: paying users keep their passive findings."""
        from pentool.modules.scanner.checks.dom_xss import DOMXSSCheck

        engine = ScanEngine(db_path=":memory:")
        engine.register_check(DOMXSSCheck())
        resp = ParsedResponse(
            status=200,
            headers={},
            body="<script>eval(location.hash.substring(1))</script>",
        )
        with patch(
            "pentool.core.license.get_session_license",
            return_value=LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
        ):
            findings = await engine.run_passive(_req(), resp)
        assert any(f.type == "dom_xss" for f in findings)

    @pytest.mark.asyncio
    async def test_active_checks_are_still_not_run_passively(self) -> None:
        """The passive filter itself is unchanged: only `passive = True` checks."""
        engine = ScanEngine(db_path=":memory:")
        check = _ProCheck()  # passive = False (BaseCheck default)
        check.ran = False
        engine.register_check(check)
        await engine.run_passive(_req(), _resp())
        assert check.ran is False


# ── 3. the active path keeps denying too ───────────────────────────────────────


class TestActivePathAlsoFailsClosed:
    """The active path already filtered on is_available(); with the fail-closed
    change it now denies on a *broken* license read as well, not just on a free one."""

    @pytest.mark.asyncio
    async def test_no_active_check_runs_when_the_license_read_raises(self) -> None:
        engine = ScanEngine(db_path=":memory:")
        check = _ProCheck()
        check.ran = False
        engine.register_check(check)
        with patch(
            "pentool.core.license.get_session_license",
            side_effect=RuntimeError("license file unreadable"),
        ):
            findings = await engine.run_active_on_requests(seed_requests=[_req()])
        assert findings == []
        assert check.ran is False

    @pytest.mark.asyncio
    async def test_active_check_runs_for_a_licensed_user(self) -> None:
        """Control: a paying user still gets the active check."""
        engine = ScanEngine(db_path=":memory:")
        check = _ProCheck()
        check.ran = False
        engine.register_check(check)
        with patch(
            "pentool.core.license.get_session_license",
            return_value=LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
        ):
            await engine.run_active_on_requests(seed_requests=[_req()])
        assert check.ran is True
