"""Runtime plumbing for the agent MCP server: lazy APIs, loop thread and jobs."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from pentool.mcp import guard

logger = logging.getLogger(__name__)


@dataclass
class RuntimeConfig:
    """Server-side policy switches (independent of the project config)."""

    db_path: str | None = None
    read_only: bool = True
    allow_active: bool = False
    unsafe_any_host: bool = False
    allowlist: list[str] | None = None
    export_dir: str | None = None


@dataclass
class Job:
    """A background job tracked by the runtime."""

    id: str
    kind: str
    state: str = "running"
    started_at: float = 0.0
    finished_at: float | None = None
    progress: dict = field(default_factory=dict)
    error: str | None = None
    result: dict | None = None


class Runtime:
    """Owns the background event loop, lazy API instances and the job registry."""

    def __init__(self, config: RuntimeConfig | None = None, cfg: Any = None) -> None:
        self.config = config or RuntimeConfig()
        self.cfg = cfg if cfg is not None else self._load_cfg()
        self._apis: dict[str, Any] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._jobs: dict[str, Job] = {}
        self._futures: dict[str, Any] = {}
        self._slots: dict[str, str] = {}
        self._counter = 0
        self._lock = threading.Lock()
        self._closed = False

    @staticmethod
    def _load_cfg() -> Any:
        try:
            from pentool.core.config import get_config

            return get_config()
        except Exception:  # logging-ok: optional config load; the server runs with defaults
            logger.debug("mcp runtime: config load failed", exc_info=True)
            return None

    # -- policy properties -------------------------------------------------

    @property
    def db_path(self) -> str | None:
        return self.config.db_path or getattr(self.cfg, "db_path", None)

    @property
    def read_only(self) -> bool:
        return bool(self.config.read_only)

    @property
    def allow_active(self) -> bool:
        return bool(self.config.allow_active)

    @property
    def unsafe_any_host(self) -> bool:
        return bool(self.config.unsafe_any_host)

    @property
    def allowlist(self) -> list[str] | None:
        return self.config.allowlist

    @property
    def export_dir(self) -> str | None:
        return self.config.export_dir

    def allowed(self, tool: str) -> bool:
        if self.allowlist is None:
            return True
        return tool in self.allowlist

    # -- lazy APIs ---------------------------------------------------------

    def api(self, name: str) -> Any:
        cached = self._apis.get(name)
        if cached is not None:
            return cached
        if name == "proxy":
            from pentool.api.proxy_api import ProxyAPI

            obj = ProxyAPI()
        elif name == "repeater":
            from pentool.api.repeater_api import RepeaterAPI

            try:
                obj = RepeaterAPI(
                    db_path=self.db_path or "",
                    timeout=getattr(self.cfg, "request_timeout", 30),
                    verify_ssl=getattr(self.cfg, "verify_ssl", True),
                )
            except TypeError:
                obj = RepeaterAPI()
        elif name == "intruder":
            from pentool.api.intruder_api import IntruderAPI

            try:
                obj = IntruderAPI(db_path=self.db_path or "")
            except TypeError:
                obj = IntruderAPI()
        elif name == "spider":
            from pentool.api.spider_api import SpiderAPI

            obj = SpiderAPI()
        elif name == "target":
            from pentool.api.target_api import TargetAPI

            try:
                obj = TargetAPI(db_path=self.db_path or "")
            except TypeError:
                obj = TargetAPI()
        elif name == "scanner":
            try:
                from pentool.api.scanner_api import ScannerAPI
            except ImportError as exc:
                raise RuntimeError("pro_module_not_installed") from exc
            try:
                obj = ScannerAPI(db_path=self.db_path or "")
            except TypeError:
                obj = ScannerAPI()
        else:
            raise KeyError(name)
        self._apis[name] = obj
        return obj

    # -- scope -------------------------------------------------------------

    def scope(self) -> list[str]:
        return guard.merge_scope(
            guard.scope_rules(self.db_path),
            list(getattr(self.cfg, "scope", []) or []),
        )

    def check_target(self, tool: str, host: str) -> dict | None:
        deny = guard.check_scope(tool, host, self.scope(), self.unsafe_any_host)
        if deny:
            return deny
        if not host:
            return None
        if guard.exact_scope_match(host, self.scope()):
            return None
        return guard.check_target_ips(host)

    # -- event loop --------------------------------------------------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            loop = self._loop
            if loop is not None and loop.is_running():
                return loop
            ready = threading.Event()

            def _runner() -> None:
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                self._loop = new_loop
                ready.set()
                new_loop.run_forever()

            thread = threading.Thread(
                target=_runner, name="pentool-mcp-loop", daemon=True
            )
            self._thread = thread
            thread.start()
            ready.wait()
            assert self._loop is not None
            return self._loop

    def submit(self, coro: Any, timeout: float | None = None) -> Any:
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        if timeout is not None:
            return fut.result(timeout)
        return fut

    def run(self, coro: Any, timeout: float = 30.0) -> Any:
        return self.submit(coro, timeout)

    # -- jobs --------------------------------------------------------------

    def submit_job(self, kind: str, factory: Callable[[], Any]) -> dict:
        with self._lock:
            busy = self._slots.get(kind)
            if busy is not None:
                return {"error": "busy", "kind": kind, "job_id": busy}
            self._counter += 1
            job_id = f"{kind}-{self._counter}"
            self._jobs[job_id] = Job(id=job_id, kind=kind, started_at=time.time())
            self._slots[kind] = job_id
        try:
            coro = factory()
        except Exception as exc:
            logger.debug("mcp runtime: job factory failed", exc_info=True)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.state = "error"
                    job.error = str(exc)
                    job.finished_at = time.time()
                if self._slots.get(kind) == job_id:
                    del self._slots[kind]
            return {"id": job_id, "kind": kind, "state": "error", "error": str(exc)}
        loop = self._ensure_loop()
        fut = asyncio.run_coroutine_threadsafe(coro, loop)
        with self._lock:
            self._futures[job_id] = fut
        fut.add_done_callback(lambda f, jid=job_id: self._on_job_done(jid, f))
        return {"id": job_id, "kind": kind, "state": "running"}

    def _on_job_done(self, job_id: str, fut: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                try:
                    value = fut.result()
                except (asyncio.CancelledError, concurrent.futures.CancelledError):
                    job.state = "cancelled"
                except Exception as exc:
                    logger.debug("mcp runtime: job failed", exc_info=True)
                    job.state = "error"
                    job.error = str(exc)
                else:
                    if isinstance(value, dict):
                        job.result = value
                    elif isinstance(value, list):
                        job.result = {"items": value}
                    else:
                        job.result = {"result": value}
                    job.state = "done"
                job.finished_at = time.time()
                if self._slots.get(job.kind) == job_id:
                    del self._slots[job.kind]
            self._futures.pop(job_id, None)

    def get_job(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def job_view(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            duration_ms = None
            if job.finished_at is not None:
                duration_ms = int((job.finished_at - job.started_at) * 1000)
            return {
                "id": job.id,
                "kind": job.kind,
                "state": job.state,
                "progress": dict(job.progress),
                "error": job.error,
                "result": job.result,
                "started_at": job.started_at,
                "finished_at": job.finished_at,
                "duration_ms": duration_ms,
            }

    def update_job_progress(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.progress.update(fields)

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            fut = self._futures.get(job_id)
        if fut is None:
            return False
        try:
            return bool(fut.cancel())
        except Exception:
            logger.debug("mcp runtime: cancel failed", exc_info=True)
            return False

    # -- teardown ----------------------------------------------------------

    def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            futures = list(self._futures.values())
        for fut in futures:
            try:
                fut.cancel()
            except Exception:
                logger.debug("mcp.runtime: cancel failed", exc_info=True)
        loop = self._loop
        if loop is not None and loop.is_running():
            for api in list(self._apis.values()):
                close = getattr(api, "close", None)
                if not callable(close):
                    continue
                try:
                    if asyncio.iscoroutinefunction(close):
                        self.run(asyncio.wait_for(close(), 2.0), timeout=3.0)
                    else:
                        close()
                except Exception:
                    logger.debug("mcp.runtime: api close failed", exc_info=True)
            try:
                loop.call_soon_threadsafe(loop.stop)
            except Exception:
                logger.debug("mcp.runtime: loop stop failed", exc_info=True)
            thread = self._thread
            if thread is not None:
                thread.join(timeout=2.0)
        with self._lock:
            self._apis.clear()
            self._futures.clear()
            self._slots.clear()
            self._loop = None
            self._thread = None
