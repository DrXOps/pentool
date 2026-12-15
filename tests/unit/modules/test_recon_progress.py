"""Recon progress: the bar follows the work, not the stage count.

Owner report (2026-12-15): the progress bar froze at 25 % while the indicator
kept blinking, and the request counter started later without moving the bar —
"the bar feels disconnected from the process". The old callback reported
`step / total_steps`, i.e. one tick per stage: 25 % was "subdomains done", and
the DNS stage that runs for minutes never touched the bar again.
"""

from __future__ import annotations

import sys
import types

import pytest

pytest.importorskip("pentool.modules.ai_discovery")

from pentool.modules.ai_discovery.runner import DiscoveryRunner


class _FakeClient:
    async def send(self, request):  # noqa: ANN001, ANN202
        return types.SimpleNamespace(status=404, body="not found", headers={"Content-Type": "text/html"})

    async def close(self) -> None:
        return None


class _Dns:
    def __init__(self, ip: str | None) -> None:
        self.first_ip = ip
        self.cname = None
        self.ip = ip
        self.mx_records = []
        self.txt_records = []


class _Resolver:
    """Answers every lookup; `delay` per wave so the runner reports several ticks."""

    def __init__(self, alive: set[str] | None = None) -> None:
        self._alive = alive or set()

    async def resolve_batch(self, hosts, concurrency: int = 10):  # noqa: ANN001, ARG002
        return {host: _Dns("1.2.3.4" if host in self._alive else None) for host in hosts}

    async def resolve(self, host: str):  # noqa: ARG002
        return _Dns(None)


class _Crt:
    async def get_subdomains_detailed(self, domain):  # noqa: ANN001, ARG002
        return types.SimpleNamespace(subdomains={"a.example.com"}, error=None)


def _runner(**kwargs) -> DiscoveryRunner:  # noqa: ANN003
    kwargs.setdefault("http_client", _FakeClient())
    kwargs.setdefault("resolver", _Resolver())
    kwargs.setdefault("crt_client", _Crt())
    kwargs.setdefault("concurrency", 4)
    kwargs.setdefault("enable_ai", False)
    kwargs.setdefault("auto_scope", False)
    return DiscoveryRunner(**kwargs)


def _wordlist_dir(tmp_path) -> object:  # noqa: ANN001
    """A tiny data dir: 12 subdomain prefixes -> several DNS waves."""
    (tmp_path / "subdomains.txt").write_text("\n".join(f"h{i}" for i in range(12)), encoding="utf-8")
    (tmp_path / "paths_common.txt").write_text("", encoding="utf-8")
    return tmp_path


def _stages_sum() -> float:
    return sum(DiscoveryRunner._STAGE_WEIGHTS.values())


def test_stage_weights_add_up_to_the_whole_bar() -> None:
    assert _stages_sum() == pytest.approx(1.0)


def test_a_single_stage_fills_the_whole_bar() -> None:
    runner = _runner()
    ranges = runner._stage_ranges({"subdomains"})
    base, end = ranges["subdomains"]
    assert base == pytest.approx(0.0)
    assert end == pytest.approx(1.0), "a one-stage run must still reach 100 %"


def test_disabled_stages_do_not_leave_a_gap() -> None:
    runner = _runner()
    ranges = runner._stage_ranges({"subdomains", "endpoints"})
    assert ranges["subdomains"][0] == pytest.approx(0.0)
    assert ranges["endpoints"][0] == pytest.approx(ranges["subdomains"][0] + ranges["subdomains"][1])
    assert ranges["endpoints"][0] + ranges["endpoints"][1] == pytest.approx(1.0)


@pytest.mark.asyncio
async def test_progress_moves_inside_a_stage_not_only_between_stages(tmp_path) -> None:  # noqa: ANN001
    """The DNS stage must produce many ticks between 0 % and 25 %, not one."""
    runner = _runner(resolver=_Resolver(alive={"a.example.com"}), data_dir=_wordlist_dir(tmp_path))
    ticks: list[tuple[int, str]] = []

    async def on_progress(msg, done, total, extra=None):  # noqa: ANN001, ANN202
        ticks.append((done, (extra or {}).get("stage", "")))

    await runner.run(
        "example.com",
        run_subdomains=True,
        run_endpoints=False,
        run_real_ip=False,
        run_param_fuzz=False,
        on_progress=on_progress,
    )

    subdomain_ticks = [done for done, stage in ticks if stage == "subdomains"]
    assert len(subdomain_ticks) > 2, "the subdomain stage reported a single tick — the bar sat frozen"
    assert subdomain_ticks == sorted(subdomain_ticks), "progress went backwards"
    assert subdomain_ticks[-1] == pytest.approx(100, abs=1)


@pytest.mark.asyncio
async def test_progress_is_monotonic_and_reaches_100_across_all_stages(tmp_path) -> None:  # noqa: ANN001
    runner = _runner(resolver=_Resolver(alive={"a.example.com"}), data_dir=_wordlist_dir(tmp_path))
    seen: list[int] = []

    async def on_progress(msg, done, total, extra=None):  # noqa: ANN001, ANN202
        seen.append(done)

    await runner.run(
        "example.com",
        run_subdomains=True,
        run_endpoints=True,
        run_real_ip=True,
        run_param_fuzz=True,
        on_progress=on_progress,
    )

    assert seen == sorted(seen), "the progress bar jumped backwards"
    assert seen[-1] == 100, "the bar never reached 100 %"
    # Every stage boundary of the weighted plan must appear.
    for expected in (0, 25, 70, 80):
        assert any(abs(value - expected) <= 2 for value in seen), f"no tick near {expected} %"


def test_the_legacy_three_argument_callback_still_works() -> None:
    """`on_progress` may be called with 3 args by external callers."""
    import asyncio

    runner = _runner()
    got: list[tuple[str, int, int]] = []

    async def legacy(msg, done, total):  # noqa: ANN001
        got.append((msg, done, total))

    asyncio.run(runner._progress("hello", 0.5, stage="endpoints"))
    runner._on_progress = legacy
    asyncio.run(runner._progress("hello", 0.5, stage="endpoints"))
    assert got == [("hello", 50, 100)]


def test_stdlib_only_imports(monkeypatch) -> None:  # noqa: ANN001
    """Guard against a hard `aiodns` import on the progress path."""
    monkeypatch.setitem(sys.modules, "aiodns", None)
    runner = _runner()
    assert runner._stage_ranges({"real_ip"})["real_ip"][1] == pytest.approx(1.0)
