"""Regression (QA-BUG-2): a failed Intruder request must carry a readable reason.

A refused connection reaches `_send_request` as a bare `TimeoutError()` whose
`str()` is empty. `error_msg = str(exc)` then stored `IntruderResult.error == ''`
and the log line read `INTRUDER: _send_request #1 error:` with nothing after the
colon — the UI showed no reason, and because `error` was falsy the adaptive
limit controller never counted the failure either.

So the error text must always name the exception type, and keep the original
message when the exception has one.
"""

from __future__ import annotations

import logging

from pentool.modules.intruder import AttackType, IntruderAttack, IntruderConfig

RAW = "GET /p0 HTTP/1.1\r\nHost: example.com\r\n\r\n"
TEMPLATE = "GET /§F§ HTTP/1.1\r\nHost: example.com\r\n\r\n"


class _RaisingClient:
    """HTTPClient stand-in whose `send` always raises the given exception."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.calls = 0

    async def send(self, req):  # noqa: ANN001 - the HTTPClient surface
        self.calls += 1
        raise self.exc

    async def close(self) -> None:
        pass


def _config(n: int = 1, *, adaptive: bool = False) -> IntruderConfig:
    return IntruderConfig(
        template=TEMPLATE,
        attack_type=AttackType.SNIPER,
        payload_sets=[[f"p{i}" for i in range(n)]],
        threads=1,
        delay_ms=0,
        timeout=2,
        adaptive=adaptive,
    )


class TestErrorTextOnRefusedConnection:
    async def test_bare_exception_still_yields_a_non_empty_reason(self) -> None:
        """The exact shape a refused connection has: `TimeoutError()` with no message."""
        client = _RaisingClient(TimeoutError())
        attack = IntruderAttack(_config(), http_client=client)

        result = await attack._send_request(1, ["p0"], RAW, client)

        assert result.error, f"error text is empty: {result.error!r}"
        assert result.error == "TimeoutError", f"expected the type name, got {result.error!r}"
        assert result.response_status is None
        assert client.calls == 1

    async def test_exception_message_is_kept_alongside_the_type(self) -> None:
        client = _RaisingClient(ConnectionResetError("connection reset by peer"))
        attack = IntruderAttack(_config(), http_client=client)

        result = await attack._send_request(1, ["p0"], RAW, client)

        assert result.error, f"error text is empty: {result.error!r}"
        assert "ConnectionResetError" in result.error
        assert "connection reset by peer" in result.error

    async def test_log_line_names_the_reason(self, caplog) -> None:
        """`_send_request #1 error:` used to print nothing after the colon."""
        client = _RaisingClient(TimeoutError())
        attack = IntruderAttack(_config(), http_client=client)

        with caplog.at_level(logging.WARNING, logger="pentool.modules.intruder"):
            await attack._send_request(1, ["p0"], RAW, client)

        line = next((r.getMessage() for r in caplog.records if "_send_request #1 error:" in r.getMessage()), "")
        assert line, f"the request-error warning was not logged: {caplog.text!r}"
        reason = line.split("error:", 1)[1].strip()
        assert reason, f"log line has no reason after the colon: {line!r}"
        assert "TimeoutError" in reason

    async def test_attack_run_reports_the_reason_and_adaptive_limits_see_it(self) -> None:
        """End to end: a refused target gives a readable error and stops the attack."""
        client = _RaisingClient(TimeoutError())
        attack = IntruderAttack(_config(adaptive=True), http_client=client)
        results: list = []
        decisions: list = []

        await attack.run(results.append, lambda done, total: None, decisions.append)

        assert len(results) == 1
        assert results[0].error, f"error text is empty: {results[0].error!r}"
        assert results[0].error == "TimeoutError"
        # The old empty string was falsy, so `observe(error='')` counted this as a
        # success and the adaptive controller never stopped a dead target.
        assert decisions, "a refused target must produce an adaptive decision"
        assert decisions[-1].stop
        assert attack.stop_reason
