"""Unit tests for pentool.mcp.runtime."""

from __future__ import annotations

import asyncio
import time

import pytest

from pentool.mcp.runtime import Job, Runtime, RuntimeConfig


@pytest.fixture
def runtime_factory(monkeypatch):
    created: list[Runtime] = []

    def _make(config: RuntimeConfig | None = None, cfg=None) -> Runtime:
        if cfg is None:
            monkeypatch.setattr(Runtime, "_load_cfg", staticmethod(lambda: None))
        rt = Runtime(config=config, cfg=cfg)
        created.append(rt)
        return rt

    yield _make
    for rt in created:
        try:
            rt.shutdown()
        except Exception:
            pass


class FakeCfg:
    scope = ["example.com"]
    request_timeout = 30
    verify_ssl = True
    db_path = None


def _wait_state(rt: Runtime, job_id: str, states, timeout: float = 2.0) -> Job:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = rt.get_job(job_id)
        if job is not None and job.state in states:
            return job
        time.sleep(0.01)
    job = rt.get_job(job_id)
    return job


def test_defaults(runtime_factory):
    rt = runtime_factory()
    assert rt.read_only is True
    assert rt.allow_active is False
    assert rt.db_path is None
    assert rt.allowed("x") is True


def test_allowlist(runtime_factory):
    rt = runtime_factory(RuntimeConfig(allowlist=["a", "b"]))
    assert rt.allowed("a") is True
    assert rt.allowed("c") is False


def test_scope_merges_cfg(runtime_factory):
    rt = runtime_factory(cfg=FakeCfg())
    assert rt.scope() == ["example.com"]


def test_check_target(runtime_factory, monkeypatch):
    from pentool.mcp import guard

    monkeypatch.setattr(guard, "resolve_ips", lambda host, resolver=None: ["93.184.216.34"])
    unsafe = runtime_factory(RuntimeConfig(unsafe_any_host=True), cfg=FakeCfg())
    assert unsafe.check_target("t", "evil.test") is None

    scoped = runtime_factory(cfg=FakeCfg())
    deny = scoped.check_target("t", "evil.test")
    assert deny is not None
    assert deny["error"] == "scope_denied"


def test_check_target_unsafe_any_host_still_checks_ips(runtime_factory, monkeypatch):
    from pentool.mcp import guard

    monkeypatch.setattr(guard, "resolve_ips", lambda host, resolver=None: ["127.0.0.1"])
    unsafe = runtime_factory(RuntimeConfig(unsafe_any_host=True), cfg=FakeCfg())
    deny = unsafe.check_target("t", "evil.test")
    assert deny is not None
    assert deny["error"] == "target_ip_denied"


def test_submit_job_lifecycle(runtime_factory):
    rt = runtime_factory()

    async def work():
        await asyncio.sleep(0.05)
        return {"ok": True}

    first = rt.submit_job("scan", work)
    assert first == {"id": "scan-1", "kind": "scan", "state": "running"}

    second = rt.submit_job("scan", work)
    assert second == {"error": "busy", "kind": "scan", "job_id": "scan-1"}

    job = _wait_state(rt, "scan-1", {"done", "error", "cancelled"})
    assert job.state == "done"
    assert job.result == {"ok": True}

    view = rt.job_view("scan-1")
    assert view is not None
    assert view["duration_ms"] is not None
    assert view["id"] == "scan-1"
    assert view["kind"] == "scan"
    assert view["state"] == "done"


def test_submit_job_error(runtime_factory):
    rt = runtime_factory()

    async def boom():
        raise RuntimeError("boom")

    submitted = rt.submit_job("scan", boom)
    assert submitted["state"] == "running"

    job = _wait_state(rt, "scan-1", {"done", "error", "cancelled"})
    assert job.state == "error"
    assert job.error is not None and "boom" in job.error


def test_update_progress_merges(runtime_factory):
    rt = runtime_factory()

    async def work():
        await asyncio.sleep(0.05)
        return {"ok": True}

    rt.submit_job("scan", work)
    rt.update_job_progress("scan-1", done=1, total=10)
    rt.update_job_progress("scan-1", total=20)
    rt.update_job_progress("missing", x=1)
    job = rt.get_job("scan-1")
    assert job.progress == {"done": 1, "total": 20}
    _wait_state(rt, "scan-1", {"done", "error", "cancelled"})


def test_cancel_job_on_finished(runtime_factory):
    rt = runtime_factory()

    async def work():
        return {"ok": True}

    rt.submit_job("scan", work)
    _wait_state(rt, "scan-1", {"done", "error", "cancelled"})
    assert rt.cancel_job("scan-1") in (True, False)


def test_shutdown_is_idempotent_and_fast(runtime_factory):
    rt = runtime_factory()

    async def work():
        await asyncio.sleep(0.05)
        return {"ok": True}

    rt.submit_job("scan", work)
    started = time.time()
    rt.shutdown()
    elapsed = time.time() - started
    assert elapsed < 3.0
    rt.shutdown()
