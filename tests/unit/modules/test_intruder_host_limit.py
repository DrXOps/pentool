"""Intruder honours the project's per-host request limit.

The attack's own `delay_ms` is a per-request sleep inside one attack; the
project setting is a shared per-host limit that must also hold when another
module is sending to the same host at the same time.
"""

from __future__ import annotations

import time

import pytest

from pentool.modules.intruder import IntruderAttack, IntruderConfig
from pentool.utils import rate_limit
from pentool.utils.parser import ParsedResponse


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def send(self, request):  # noqa: ANN001, ARG002
        self.calls.append(time.monotonic())
        return ParsedResponse(status=200, reason="OK", headers={}, body="ok")

    async def close(self) -> None:
        return None


TEMPLATE = "GET /?id=§1§ HTTP/1.1\r\nHost: example.com\r\n\r\n"


@pytest.fixture(autouse=True)
def _clean_limit():
    rate_limit.reset()
    yield
    rate_limit.reset()


@pytest.mark.asyncio
async def test_attack_requests_are_paced_by_the_project_limit() -> None:
    rate_limit.set_rate_limit(10.0)  # 100 ms per request to example.com
    client = FakeClient()
    config = IntruderConfig(
        template=TEMPLATE,
        attack_type="sniper",
        payload_sets=[["a", "b", "c", "d"]],
        threads=4,
        delay_ms=0,
        adaptive=False,
    )
    attack = IntruderAttack(config, http_client=client)

    await attack.run(lambda result: None, lambda done, total: None)

    assert len(client.calls) == 4
    gaps = [b - a for a, b in zip(client.calls, client.calls[1:])]
    assert all(gap >= 0.08 for gap in gaps), f"intruder ignored the per-host limit: {gaps}"


@pytest.mark.asyncio
async def test_attack_without_a_limit_flows_freely() -> None:
    rate_limit.set_rate_limit(0)
    client = FakeClient()
    config = IntruderConfig(
        template=TEMPLATE,
        attack_type="sniper",
        payload_sets=[["a", "b", "c", "d"]],
        threads=4,
        delay_ms=0,
        adaptive=False,
    )
    attack = IntruderAttack(config, http_client=client)

    started = time.monotonic()
    await attack.run(lambda result: None, lambda done, total: None)
    assert time.monotonic() - started < 1.0
    assert len(client.calls) == 4
