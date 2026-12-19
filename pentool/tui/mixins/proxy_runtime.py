"""ProxyRuntimeMixin — Proxy start/stop runtime for the App.

Extracted from PentoolApp (stage 5.1, proxy-runtime domain) so the app class
stays thin and the start/stop/toggle path is tested in one place.

The mixin expects its host (the App) to expose:
    _proxy            — ProxyServer OR ProxyClient instance (or None)
    _proxy_engine     — str: 'daemon' (isolated ProxyClient) or 'memory'
                        (legacy in-process ProxyServer on a daemon thread). The
                        host decides; default 'memory' keeps existing behaviour.
    _proxy_thread     — threading.Thread | None
    _proxy_loop       — asyncio.AbstractEventLoop | None
    _project_loaded   — bool (project DB switch finished)
    _cfg              — Config (for cert_dir etc.)
    notify()          — from NotificationsMixin
    run_worker(), call_after_refresh(), call_from_thread()
    _update_status(), _update_proxy_screen_labels(), _update_dashboard_proxy_status()
"""

from __future__ import annotations

import asyncio
import logging
import threading

from pentool.core.activity import set_activity

logger = logging.getLogger(__name__)


class ProxyRuntimeMixin:
    """Mix-in for proxy start/stop (memory or daemon backend)."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Guard against concurrent proxy start/stop races (e.g. toggle button
        # pressed twice quickly, or an auto-start racing a manual stop). Holding
        # this lock serialises start() vs stop() so the daemon is never spawned
        # while a previous one still holds the port.
        self._proxy_transition_lock = threading.Lock()

    def _engine(self) -> str:
        """Which proxy backend is active (host decides; default 'memory')."""
        try:
            return getattr(self, "_proxy_engine", "memory")  # type: ignore[attr-defined]
        except Exception:
            return "memory"

    def action_toggle_proxy(self) -> None:
        if self._proxy is None:  # type: ignore[attr-defined]
            return
        if self._proxy.is_running:  # type: ignore[attr-defined]
            # Stop asynchronously so the TUI thread isn't frozen for up to
            # ~10s while proxy.stop() + thread join complete (the Stop button
            # currently felt slow/unresponsive on a busy proxy).
            self.run_worker(self._stop_proxy_async(notify=True))  # type: ignore[attr-defined]
        else:
            if not self._project_loaded:  # type: ignore[attr-defined]
                # Project DB switch/open (auto-open at startup, New/Open
                # Project) is still finishing in the background — starting
                # the proxy now would race HttpStorage.switch_db() (its
                # connection may be mid-close/reopen) and silently lose or
                # fail to persist the first captured requests. _project_loaded
                # is set as soon as the DB switch itself completes (see
                # ProjectManager._do_switch) — the other screens may still be
                # reloading, but that's independent of Proxy.
                self.notify(  # type: ignore[attr-defined]
                    "Project is still opening — wait a couple of seconds before starting Proxy",
                    severity="warning",
                    timeout=4,
                )
                return
            self._start_proxy(notify=True)

    def _set_proxy_transition(self, state: str) -> None:
        """Header/indicator "starting…" state (the owner's spinner request)."""
        try:
            screen = self.module_screen("proxy")  # type: ignore[attr-defined]
            if screen is not None:
                screen._proxy_transition = state
                screen.refresh_header()
        except Exception:
            logger.debug("proxy: transition state not shown", exc_info=True)

    def _start_proxy(self, *, notify: bool = False) -> None:
        """Start the proxy.

        ``notify=False`` is the automatic start (project seed / first launch): it must not
        pop "Proxy started" — the header and the blinking indicator already say so, and the
        "stopped → started" pair at startup read as an error.
        """
        if self._proxy is None or self._proxy.is_running:  # type: ignore[attr-defined]
            return
        if not self._proxy_transition_lock.acquire(blocking=False):
            logger.warning("APP: _start_proxy skipped — another start/stop is in progress")
            return
        try:
            logger.info("APP: _start_proxy: starting proxy on %s:%d", self._proxy.host, self._proxy.port)
            self._set_proxy_transition("starting")
            set_activity("proxy", True)

            if self._engine() == "daemon":
                self._start_proxy_daemon(notify=notify)
            else:
                self._start_proxy_memory(notify=notify)
            self._set_proxy_transition("")
        finally:
            self._proxy_transition_lock.release()

    def _proxy_bind_error_text(self, exc: Exception) -> str:
        """User-facing proxy start failure text: always names the port.

        "address already in use" (errno 98 on POSIX / 10048 on Windows) is by far
        the most common start failure — the user needs to know *which* port is
        taken and what to do about it, not a bare traceback.
        """
        port = getattr(self._proxy, "port", "?")  # type: ignore[attr-defined]
        haystack = f"{exc} {getattr(exc, 'errno', '') or ''}".lower()
        in_use = (
            "address already in use" in haystack
            or "eaddrinuse" in haystack
            or "errno 98" in haystack
            or "errno 10048" in haystack
            or " 98 " in haystack
            or getattr(exc, "errno", None) in (98, 10048)
        )
        if in_use:
            return (
                f"Proxy failed to start on port {port}: address already in use. "
                "Change the port in Settings → Proxy or free the port."
            )
        return (
            f"Proxy failed to start on port {port}: {exc}. "
            "Check the port in Settings → Proxy."
        )

    def _start_proxy_daemon(self, *, notify: bool = True) -> None:
        """Start daemon proxy (synchronous, events re-emitted to EventBus)."""
        try:
            self._proxy.start()  # type: ignore[attr-defined]
            self._update_status()  # type: ignore[attr-defined]
            self._update_proxy_screen_labels()  # type: ignore[attr-defined]
            self._update_dashboard_proxy_status(True)  # type: ignore[attr-defined]
            set_activity("proxy", True)
            if notify:
                self.notify(  # type: ignore[attr-defined]
                    f"● Proxy :{self._proxy.port}",
                    severity="success",  # type: ignore[attr-defined]
                )
            logger.info("Proxy started on port %s (daemon engine)", self._proxy.port)  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001
            self.err(exc, self._proxy_bind_error_text(exc))

    def _start_proxy_memory(self, *, notify: bool = True) -> None:
        """Start the legacy in-memory ProxyServer on a daemon thread."""

        def _run_proxy_loop() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._proxy_loop = loop  # type: ignore[attr-defined]
            try:
                loop.run_until_complete(self._proxy_main())  # type: ignore[attr-defined]
            finally:
                loop.close()
                self._proxy_loop = None  # type: ignore[attr-defined]

        self._proxy_notify_on_start = notify  # type: ignore[attr-defined]
        self._proxy_thread = threading.Thread(  # type: ignore[attr-defined]
            target=_run_proxy_loop, daemon=True, name="proxy"
        )
        self._proxy_thread.start()  # type: ignore[attr-defined]

    async def _proxy_main(self) -> None:
        """Proxy entry point — runs in a separate event loop."""
        try:
            await self._proxy.start()  # type: ignore[attr-defined]
            self.call_from_thread(self._update_status)  # type: ignore[attr-defined]
            self.call_from_thread(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
            self.call_from_thread(self._update_dashboard_proxy_status, True)  # type: ignore[attr-defined]
            self.call_from_thread(set_activity, "proxy", True)  # type: ignore[attr-defined]
            if getattr(self, "_proxy_notify_on_start", True):
                self.call_from_thread(  # type: ignore[attr-defined]
                    self.notify,
                    f"● Proxy :{self._proxy.port}",
                    severity="success",  # type: ignore[attr-defined]
                )
            logger.info("Proxy started on port %s", self._proxy.port)
            async with self._proxy._server:  # type: ignore[attr-defined]
                await self._proxy._server.serve_forever()  # type: ignore[attr-defined]
        except Exception as exc:
            logger.error("Proxy error: %s", exc)
            self.err(exc, self._proxy_bind_error_text(exc))
        finally:
            self.call_from_thread(self._update_status)  # type: ignore[attr-defined]
            self.call_from_thread(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
            self.call_from_thread(self._update_dashboard_proxy_status, False)  # type: ignore[attr-defined]

    def _stop_proxy(self, *, notify: bool = False) -> None:
        """Synchronous proxy stop (direct socket cmd for daemon, async for memory engine)."""
        set_activity("proxy", False)
        logger.info("APP: _stop_proxy called")
        if self._engine() == "daemon":
            return self._stop_proxy_daemon()
        # 'memory' engine — run async stop synchronously
        if self._proxy and self._proxy.is_running and self._proxy_loop:  # type: ignore[attr-defined]
            future = asyncio.run_coroutine_threadsafe(
                self._proxy.stop(),
                self._proxy_loop,  # type: ignore[attr-defined]
            )
            try:
                future.result(timeout=1.5)
            except Exception as e:
                logger.warning("APP: proxy.stop() error or timeout: %s", e)
                if self._proxy_loop and not self._proxy_loop.is_closed():  # type: ignore[attr-defined]
                    try:

                        def _cancel_all():
                            for t in asyncio.all_tasks(self._proxy_loop):  # type: ignore[attr-defined]
                                t.cancel()

                        self._proxy_loop.call_soon_threadsafe(_cancel_all)  # type: ignore[attr-defined]
                    except Exception as exc:
                        # The hung proxy tasks were not cancelled: the thread below
                        # may never see the stop, and the port stays occupied.
                        logger.debug("APP: proxy tasks not cancelled: %s", exc)
        if self._proxy_thread and self._proxy_thread.is_alive():  # type: ignore[attr-defined]
            self._proxy_thread.join(timeout=1.5)  # type: ignore[attr-defined]
            if self._proxy_thread.is_alive():  # type: ignore[attr-defined]
                logger.warning("APP: proxy thread did not stop in 1.5s — port 8080 may still be in use")
        self.call_after_refresh(self._update_status)  # type: ignore[attr-defined]
        self.call_after_refresh(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
        if notify:
            self.call_after_refresh(
                self.notify,
                "○ Proxy stopped",
                severity="warning",  # type: ignore[attr-defined]
            )

    async def _stop_proxy_async(self, *, notify: bool = False) -> None:
        """Async proxy stop for use from async workers (project switch, quit).

        For 'memory' engine: awaits proxy.stop() in the proxy loop without
        blocking the TUI thread, then polls for thread exit in 100ms steps
        (up to ~2s). For 'daemon' engine: delegates to the async daemon stop.
        """
        set_activity("proxy", False)
        logger.info("APP: _stop_proxy_async called")
        if self._engine() == "daemon":
            # `await`, not `return`: the daemon stop is itself a coroutine, and
            # returning it un-awaited meant the stop never ran. The project switch
            # then continued to the next DB while the proxy was still writing
            # into the previous one — which is exactly "history is empty again".
            await self._stop_proxy_daemon_async()
            return
        if self._proxy and self._proxy.is_running and self._proxy_loop:  # type: ignore[attr-defined]
            future = asyncio.run_coroutine_threadsafe(
                self._proxy.stop(),
                self._proxy_loop,  # type: ignore[attr-defined]
            )
            try:
                await asyncio.wait_for(asyncio.wrap_future(future), timeout=1.5)
            except asyncio.TimeoutError:
                logger.warning("APP: proxy.stop() (async) timed out")
        loop = asyncio.get_running_loop()
        proxy_thread = self._proxy_thread  # type: ignore[attr-defined]
        if proxy_thread is not None:
            for _ in range(20):
                alive = await loop.run_in_executor(None, proxy_thread.is_alive)
                if not alive:
                    break
                await asyncio.sleep(0.1)
        self.call_after_refresh(self._update_status)  # type: ignore[attr-defined]
        self.call_after_refresh(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
        if notify:
            self.call_after_refresh(
                self.notify,
                "○ Proxy stopped",
                severity="warning",  # type: ignore[attr-defined]
            )

    def _stop_proxy_daemon(self, *, notify: bool = False) -> None:
        """Stop the daemon-backed proxy synchronously (Stop button / Ctrl+Q)."""
        set_activity("proxy", False)
        logger.info("APP: _stop_proxy_daemon called")
        with self._proxy_transition_lock:
            try:
                if self._proxy:
                    self._proxy.stop()  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                logger.warning("APP: proxy (daemon) stop error: %s", exc)
        self.call_after_refresh(self._update_status)  # type: ignore[attr-defined]
        self.call_after_refresh(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
        if notify:
            self.call_after_refresh(  # type: ignore[attr-defined]
                self.notify,
                "○ Proxy stopped",
                severity="warning",  # type: ignore[attr-defined]
            )

    async def _stop_proxy_daemon_async(self, *, notify: bool = False) -> None:
        """Stop the daemon-backed proxy without blocking the TUI thread.

        stop() is a bounded socket command that itself terminates the daemon
        process; run it off the TUI thread so the UI thread isn't frozen.
        """
        set_activity("proxy", False)
        logger.info("APP: _stop_proxy_daemon_async called")
        # Serialise against a concurrent start so we never stop() the proxy
        # mid-spawn (which would leave the port half-bound and a stray daemon).
        with self._proxy_transition_lock:
            try:
                if self._proxy:
                    await asyncio.to_thread(self._proxy.stop)  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001
                logger.warning("APP: proxy (daemon) stop async error: %s", exc)
        self.call_after_refresh(self._update_status)  # type: ignore[attr-defined]
        self.call_after_refresh(self._update_proxy_screen_labels)  # type: ignore[attr-defined]
        if notify:
            self.call_after_refresh(  # type: ignore[attr-defined]
                self.notify,
                "○ Proxy stopped",
                severity="warning",  # type: ignore[attr-defined]
            )
