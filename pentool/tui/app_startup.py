"""Startup, URL-seeding and browser-fetch wiring of the Pentool TUI app.

Extracted from `PentoolApp` (ARCH-APP-2): `on_mount`, GC freeze, auto-open,
`--url` project seeding/browser fetch and update checks live here. The App
keeps thin delegates so Textual lifecycle dispatch (`on_mount` must be on the
direct App class) and existing monkeypatch seams keep working. Behaviour, log
messages and worker calls are unchanged.
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from textual.app import InvalidThemeError

from pentool import __version__
from pentool.core.logging import get_logger, setup_logging
from pentool.proxy.client import ProxyClient
from pentool.services.project_settings import init_project_db
from pentool.tui.messages import SendUrlToTarget
from pentool.utils.custom_headers import get_headers, lightpanda_args

logger = get_logger(__name__)


def _setup_faulthandler(log_file: str) -> None:
    """Install faulthandler to dump thread stacks on crash (best-effort)."""
    try:
        import faulthandler
        import signal as _signal

        path = str(log_file)
        try:
            _fh = open(path, "a", buffering=1)
        except OSError:
            # Fall back to stderr if the configured log path isn't writable.
            _fh = None
        faulthandler.enable(file=_fh, all_threads=True) if _fh is not None else faulthandler.enable(all_threads=True)
        for _sig in (_signal.SIGUSR1, _signal.SIGUSR2):
            try:
                # chain=False deliberately: faulthandler prints the stacks and
                # swallows the signal, so `kill -USR1 <pid>` is a pure on-demand
                # dump that does NOT terminate the process (chain=True would
                # re-raise to the default SIG_DFL and kill it).
                (
                    faulthandler.register(
                        _sig,
                        file=_fh,
                        chain=False,
                        all_threads=True,
                    )
                    if _fh is not None
                    else faulthandler.register(_sig, chain=False, all_threads=True)
                )
            except (ValueError, OSError):
                pass
    except Exception as exc:
        # faulthandler is "just in case" diagnostics: its absence must not
        # block startup, but staying silent about it is not allowed either (ADR-6).
        logger.debug("faulthandler setup skipped: %s", exc, exc_info=True)


def _release_pyarrow_thread() -> None:
    """Let pyarrow's jemalloc arena release its worker thread immediately.

    pyarrow starts a non-daemon thread that otherwise lives until ``os._exit``,
    which makes a plain quit hang for a moment. The call is best-effort and has
    exactly two expected refusals: pyarrow is not installed (``ImportError`` —
    it is an optional dependency of the payload engine) and the wheel was built
    without jemalloc (``ArrowNotImplementedError``, a ``RuntimeError``). Both
    are named here instead of a blanket ``except Exception``: a signature change
    in pyarrow must fail loudly rather than be filed under "no jemalloc".
    """
    try:
        import pyarrow as pa

        pa.jemalloc_set_decay_ms(0)
    except (ImportError, RuntimeError) as exc:
        # The pyarrow thread will live until os._exit — the exit is delayed for a
        # moment rather than broken; the log entry explains why the delay exists.
        logger.debug("jemalloc decay not configured: %s", exc)


def _freeze_gc_after_startup(app: Any) -> None:
    """Move the mounted object graph to the permanent generation.

    Measured: 400 collections in a short session, six of them pausing >10 ms with a
    worst case of ~58 ms in the middle of a module switch. The collector rescans
    screens, tables and style objects that live for the whole process. `gc.freeze()`
    marks what is alive now as permanent, so those scans stop paying for it.
    Called once, after the first frame.
    """
    import gc

    try:
        before = gc.get_count()
        gc.freeze()
        logger.debug("gc: frozen after startup (count before: %s)", before)
    except Exception:  # noqa: BLE001 - a GC hint must never break startup
        logger.debug("gc: freeze failed", exc_info=True)


async def on_mount(app: Any) -> None:
    # Same clock as the package import and `__main__`: the log then reads as
    # one timeline from "process started" to "first paint", which is what the
    # 10-seconds-to-dashboard complaint needs in order to be attributed.
    from pentool._startup_clock import mark as _startup_mark

    _startup_mark("on_mount begin")
    setup_logging(app._cfg.log_file, app._cfg.log_level)
    _setup_faulthandler(app._cfg.log_file)
    app._guard_forward_event()
    # Point the hints row at the starting module (dashboard).
    app._hints_module = "dashboard"
    app._render_hints()
    app.call_after_refresh(app._freeze_gc_after_startup)
    # And draw the header for the start screen (Dashboard has no spec, so the
    # second row stays hidden until a module that describes one is opened).
    app._refresh_header()

    # _exit_caller_stack removed — dead code (was always empty, see __init__).

    try:
        await init_project_db(app._cfg.db_path)
        _startup_mark("project db ready")
    except Exception:
        # Without a schema no module can open a project: the app starts, but
        # everything that writes to the DB will fail with its own errors.
        logger.exception("DB init failed")

    if app._proxy_engine == "daemon":
        # Isolated: ProxyClient facade over the daemon subprocess. Events
        # come back over the event socket and are re-emitted into the TUI
        # EventBus by the client's reader thread, so downstream subscribers
        # (ProxyService → HttpStorage, ProxyScreen) behave as before.
        app._proxy = ProxyClient(
            host=app._cfg.proxy_host,
            port=app._cfg.proxy_port,
            cert_dir=app._cfg.cert_dir,
            db_path=app._cfg.db_path,
        )
    else:
        # Legacy fallback: in-process ProxyServer on a daemon thread.
        # Built through the API layer, which is the only layer allowed to
        # import `modules.proxy` — and which imports it lazily, because it
        # pulls aiohttp and `pentool.utils.cert` (cryptography) into the
        # process while the default daemon engine needs neither.
        app._proxy = app._proxy_api.create_proxy(
            host=app._cfg.proxy_host,
            port=app._cfg.proxy_port,
            cert_dir=app._cfg.cert_dir,
            db_path=app._cfg.db_path,
        )
    # Startup prefs. For ProxyClient these property setters only cache the
    # value while no socket exists; start() pushes them into the daemon.
    app._proxy.intercept_enabled = app._cfg.intercept_enabled
    # Sync scope from config into Proxy
    if app._cfg.scope:
        app._proxy.scope = list(app._cfg.scope)
        logger.info("APP: scope loaded from config: %s", app._cfg.scope)

    # Inject Proxy into the API layer
    app._proxy_api.set_proxy(app._proxy)

    # The service already reached ProxyScreen through its constructor;
    # only storage still has to be opened. Run init_storage synchronously
    # and WAIT for it to complete before auto-opening the last project
    # (which calls switch_db).
    try:
        await app._proxy_service.init_storage()
        _startup_mark("proxy storage ready")
        logger.info("APP: ProxyService init_storage completed")
    except Exception:
        # The proxy storage did not open: request history is not recorded and
        # the Proxy screen shows emptiness while traffic is live.
        logger.exception("ProxyService.init_storage failed")

    # The current project's custom request header is read from its DB and
    # pushed to the proxy process before the user can start sending anything.
    await app.load_custom_header()
    # Same for the project's per-host request limit: Scanner/Intruder/Recon
    # read it from the process-wide limiter before each target request.
    await app.load_host_limit()

    # Initialize global Event Bus and subscribe app-level handlers.
    # Subscriptions live on `PentoolApp._subscribe_bus_handlers` so the
    # unsubscribe_all calls in `action_quit` stay in the same module.
    app._subscribe_bus_handlers()

    app._update_status()
    logger.info("Pentool TUI started")

    # Pre-generate CA certificate in background — so that by the time
    # "Start Proxy" is pressed it is already ready and doesn't slow startup (option C)
    app.run_worker(app._prewarm_ca(), exclusive=False, thread=False)
    app.call_after_refresh(lambda: _startup_mark("first paint"))
    _startup_mark("on_mount end (workers scheduled)")

    _release_pyarrow_thread()

    from pentool.utils.terminal_check import get_terminal_warning

    warning = get_terminal_warning()
    if warning:
        app.notify(warning, severity="warning", timeout=6)

    app.apply_terminal_opacity_on_start()

    # Handle SIGTERM — graceful shutdown on kill/systemd stop (10.2)
    app._setup_signal_handlers()

    # R-16: subscribe to config changes — SettingsScreen will notify us
    # NOTE: do NOT name this _on_config_changed — Textual treats any method
    # matching _(on_)<MessageClass> as a message handler and calls it with the
    # Message object instead of dict, causing an infinite post_message loop.
    app._cfg.add_observer(app._cfg_observer_cb)

    # Apply saved theme
    saved_theme = getattr(app._cfg, "theme", "textual-dark")
    try:
        app.theme = saved_theme
    except InvalidThemeError as exc:
        # The theme from config is a user choice, and if it stopped existing
        # (renamed in a newer Textual) the app stays on the default dark one.
        # Without a log entry this is indistinguishable from "the setting was
        # not saved". Exactly `InvalidThemeError` is caught, the error Textual
        # raises for an unregistered name.
        logger.debug("saved theme %r not applied: %s", saved_theme, exc)

    # Auto-save (Block 3.3) — start if enabled in config
    app._setup_auto_save()

    # Lock Scanner tab if no valid license with scanner_pro feature
    app._refresh_tab_locks()

    # Seed target URL(s) passed via `pentool --url ...` — a NEW project for
    # the target is created, proxy on, target populated, ready to audit.
    # When --url is given we do NOT auto-open the last project.
    pending = getattr(app, "_pending_start_urls", None)
    if pending:
        app.run_worker(app._seed_pending_urls(list(pending)), exclusive=False, thread=False)
    elif getattr(app, "_pending_open_last", False):
        # --last flag: auto-open the most recent project
        app.run_worker(app._auto_open_last_project(), exclusive=False, thread=False)
    # else: no --last, no --url — start with empty project

    # Check for updates in background (if enabled in settings)
    if getattr(app._cfg, "check_updates", True):
        app.run_worker(app._check_for_updates(), exclusive=False, thread=False)

    # Check for a newer PRO build in background (if a PRO license is
    # active) — closes the gap where pentool-pro ships a fix but an
    # already-activated machine keeps running the stale code forever,
    # since the PRO package otherwise only downloads once, at activation.
    app.run_worker(app._check_for_pro_update(), exclusive=False, thread=False)

    # Global AI: if the master switch was left ON (persisted), bring up the
    # MCP server and make AI controls visible right away. If OFF, hide them.
    app._start_ai_if_enabled()

    # -- DEV-ONLY (promo screencasts) ------------------------------
    # Mini-server with widget coordinates for precise xdotool clicks while
    # recording video. Hooked up STRICTLY optionally and never breaks a
    # release: needed only when PENTOOL_COORDS_FILE=<abs.path> (gitignored
    # tools/dev/coords_server.py) AND PENTOOL_COORDS_PORT are set. In normal
    # development/release the env vars are absent — so this is a quiet return.
    try:
        import importlib.util
        import os as _os

        _cspath = _os.environ.get("PENTOOL_COORDS_FILE")
        if _cspath and _os.path.exists(_cspath):
            _spec = importlib.util.spec_from_file_location("_dev_coords_server", _cspath)
            if _spec and _spec.loader:
                _mod = importlib.util.module_from_spec(_spec)
                _spec.loader.exec_module(_mod)
                _mod.activate_coords_worker(app)
    except Exception as exc:  # also log to /tmp (recording diagnostics)
        # The broad `except` here is justified and named deliberately: an
        # arbitrary external file is executed (`exec_module`), and it can fail
        # with anything. The error goes to both the app log and /tmp — the
        # latter is for the recording script, which reads the file past the log.
        logger.exception("coords activation failed: %s", exc)
        try:
            import traceback as _tb

            # Deliberate exception to "file I/O never runs on the UI thread": this is a
            # dev-only diagnostic on a one-shot failure path (a recording script reads
            # the file), not a handler that runs on user data.
            with open("/tmp/pentool_coords_err.log", "a") as _f:
                _f.write(f"PENTOOL coords activation error: {exc!r}\n")
                _tb.print_exc(file=_f)
        except OSError as log_exc:
            # Already in the "failed to record the error" branch: the only thing
            # left is not to bring the app down because of diagnostics.
            logger.debug("coords activation error not recorded: %s", log_exc)


async def _auto_open_last_project(app: Any) -> None:
    """Open the last project from recent_projects at startup."""
    await asyncio.sleep(0.2)  # give Textual time to render the UI
    recent = getattr(app._cfg, "recent_projects", [])
    if not recent:
        return
    path = recent[0]
    if not os.path.exists(path):
        logger.info("APP: last project not found: %s", path)
        return
    logger.info("APP: auto-opening last project: %s", path)
    # Use the same exclusive worker path as manual open — no races
    app._pm.switch_project_db(path, is_new=False)


async def _store_pending_history_rows(app: Any, urls: list[str]) -> list[int]:
    """Put a "fetch started" row into Proxy history so the history is not empty.

    Returns the row ids, so the result can be written into the same rows afterwards.
    A failure here must not stop the fetch: the rows are a convenience, not the goal.
    """
    if app._proxy_service is None:
        return []
    from datetime import datetime
    from uuid import uuid4

    from pentool.utils.intercepted_request import InterceptedRequest
    from pentool.utils.urls import normalize_url

    rows: list[int] = []
    for url in urls:
        try:
            entry = InterceptedRequest(
                id=f"pending-{uuid4().hex[:8]}",
                method="GET",
                url=normalize_url(url),
                headers={},
                body="",
                timestamp=datetime.now(),
                state="forwarded",
                response=None,
            )
            row_id = await app._proxy_service.store_request(entry)
            if row_id is not None:
                rows.append(row_id)
        except Exception:
            logger.warning("seed: pending history row not stored for %s", url, exc_info=True)
    return rows


async def _finalize_pending_history_rows(app: Any, rows: list[int]) -> None:
    """Drop the placeholder rows that kept the history non-empty during the fetch.

    They were never requests: the real captured traffic lands as its own rows. Writing a
    status message into their *comment* field (the old behaviour) also lit the 💬 marker on
    a request the user never commented on — "a comment appeared out of nowhere".
    """
    if app._proxy_service is None or not rows:
        return
    for row_id in rows:
        try:
            await app._proxy_service.delete_request(row_id)
        except Exception:
            logger.debug("seed: placeholder row %s not removed", row_id, exc_info=True)


async def _seed_pending_urls(app: Any, urls: list[str]) -> None:
    """Seed targets from --url flag into Target/SiteMap."""
    await asyncio.sleep(0.6)  # let the TUI render first

    # Create a NEW project for this target (do not reuse the last project).
    # Awaited on purpose: everything below (proxy start, Lightpanda fetch)
    # captures traffic into whatever DB is open at that moment. Fired and
    # forgotten, the switch landed *after* the fetch, so the requests were
    # written into the previously open DB and the new project's history
    # stayed empty — "with --url I don't see any request in the history".
    try:
        new_path = app._project_path_for_target(urls[0])
        await app._pm.switch_project_db_awaited(new_path, is_new=True)
    except Exception:
        # No project — no capture: an empty start with a reason in the log
        # is better than the target's traffic landing in another project's
        # history, which is what the racing switch used to produce.
        logger.exception("seed: new project create failed — seed aborted")
        return

    # The seed writes into Target (the URL itself and, right below, the
    # host's scope), so the screen has to exist even though the user has not
    # opened it: with lazy screens it is not in the DOM until asked for.
    try:
        await app.ensure_module_screen("target")
    except Exception:
        # Without Target the seed still gives a running proxy and a project;
        # say so instead of dropping the flag's effect silently.
        logger.exception("seed: Target screen not mounted")

    for url in urls:
        try:
            from pentool.utils.parser import ParsedRequest
            from pentool.utils.urls import normalize_url

            # Target gets the same interpretation of the target as the fetch does: a
            # scheme-less `host:port` used to land in the tree as an unparseable URL.
            app.post_message(SendUrlToTarget(ParsedRequest(method="GET", url=normalize_url(url))))
        except Exception:
            # The host from --url never landed in Target: the flag fired but the
            # target is not in the tree — so a traceback is needed, not a line.
            logger.exception("seed: url %s not seeded", url)

    real = bool(getattr(app, "_pending_start_browser", False))
    # `--no-browser` (or the missing-browser fallback, which the CLI reports as
    # `_pending_start_browser = False`): one plain HTTP request through the proxy.
    # `real` stays False, so the browser fetch is skipped — but the request must
    # still happen, or the seeded project opens with an empty HTTP History.
    plain_http = bool(getattr(app, "_pending_start_plain_http", False)) or not real
    use_ai = bool(getattr(app, "_pending_start_ai", False))

    # If --ai flag was passed, start the MCP server and enable AI
    if use_ai:
        try:
            from pentool.services.ai.factory import start_ai

            app.run_worker(start_ai(app._cfg, _force=True))
            logger.info("seed: --ai: starting MCP server")
        except Exception:
            # --ai did not start: the AI panel stays inactive even though the
            # flag was passed — only a traceback shows the reason.
            logger.exception("seed: --ai start failed")
        try:
            from pentool.core.config import get_config

            cfg = get_config()
            cfg.ai_enabled = True
        except Exception:
            # The --ai flag only stays on in config: if writing it failed, the
            # next launch will already be without AI, and without a log entry
            # there is no way to guess that.
            logger.exception("seed: --ai flag not persisted")

    # Start the proxy so --real traffic (and subsequent manual use) can be
    # intercepted and land in the project.
    proxy_started = False
    try:
        if not (app._proxy and app._proxy.is_running):
            app._start_proxy(notify=False)  # automatic start: no toast
            proxy_started = True
    except Exception:
        # The proxy did not come up — with --real traffic will not go through
        # it at all, so the project stays empty with no visible reason.
        logger.exception("seed: proxy start failed")

    logger.info(
        "seed: --url(browser)=%s proxy_started=%s proxy_running=%s",
        real,
        proxy_started,
        bool(app._proxy and app._proxy.is_running),
    )
    # Auto-scope: the host is added to scope ALWAYS with --real, even if the
    # fetch failed. Without this the host lands in neither SiteMap.scope nor
    # ProxyServer.scope, and tech detection does not run.
    for target_url in urls:
        try:
            from urllib.parse import urlparse

            from pentool.tui.mixins.auto_scope import _force_scope_host

            parsed = urlparse(target_url)
            host = parsed.netloc or parsed.hostname or target_url
            logger.info("seed: force-scope %s (real=%s)", host, real)
            _force_scope_host(host, app)
        except Exception:
            # The host did not get into scope: requests to it land in Proxy
            # history as out-of-scope, and tech detection does not run at all.
            logger.exception("seed: force-scope failed for %s", target_url)

    if real or plain_http:
        # A row per target right away: the browser takes ~1 s to start, and an empty
        # history in that window reads as "nothing works".
        pending_rows = await app._store_pending_history_rows(urls)
        try:
            if real:
                # Actually fetch the target(s) through the proxy so real requests
                # show up in the project (not just a dry seed entry).
                logger.info("--url: calling _do_real_fetch for %s", urls)
                # Run the WHOLE browser fetch in an executor thread (time.sleep,
                # subprocess.run) — Textual's loop doesn't pump `await
                # asyncio.sleep()` inside this worker, which hung the old async
                # wait-loop and produced zero logs/children.
                loop = asyncio.get_running_loop()
                ok = await asyncio.wait_for(loop.run_in_executor(None, app._do_browser_fetch_sync, urls), timeout=140)
                logger.info("--url: fetch done ok=%s", ok)
                if ok:
                    app.call_after_refresh(app._refresh_target_tree)
                else:
                    app.notify(
                        "--url: browser fetch didn't capture traffic",
                        severity="warning",
                        timeout=6,
                    )
            else:
                # --no-browser (or the missing-browser fallback): one plain HTTP
                # request per target through the proxy, no JS. `real` is False here,
                # so this is the only path that produces the promised request.
                proxy_host = (app._proxy.host if app._proxy else None) or "127.0.0.1"
                proxy_port = (app._proxy.port if app._proxy else None) or 8080
                proxy_url = f"http://{proxy_host}:{proxy_port}"
                ca_path = os.path.join(app._cfg.cert_dir, "ca.crt")
                logger.info("--url: --no-browser: plain HTTP fetch for %s via %s", urls, proxy_url)
                # Blocking urllib I/O: executor thread, so the TUI keeps painting.
                loop = asyncio.get_running_loop()
                ok = await loop.run_in_executor(None, app._do_http_fallback_fetch, urls, proxy_url, ca_path)
                logger.info("--url: plain HTTP fetch done ok=%s", ok)
                if ok:
                    app.call_after_refresh(app._refresh_target_tree)
                else:
                    app.notify(
                        "--url: plain HTTP request didn't capture traffic",
                        severity="warning",
                        timeout=6,
                    )
        except Exception as exc:
            logger.exception("seed: --url fetch failed")
            from pentool.core.error_guard import err

            err(exc, "--url browser fetch failed", app, severity="warning")
        finally:
            await app._finalize_pending_history_rows(pending_rows)

    proxy_ready = proxy_started or bool(app._proxy and app._proxy.is_running)
    ready = "proxy on, ready to audit" if proxy_ready else "ready to audit"
    app.notify(f"New project for {len(urls)} URL(s) — {ready}.", timeout=6)


def _do_browser_fetch_sync(app: Any, urls: list[str]) -> bool:
    """Fetch URLs through proxy via headless Chrome in executor thread (avoids asyncio hang)."""
    import subprocess
    import time

    # The proxy starts async via _start_proxy — wait up to ~10s (time.sleep).
    waited = 0
    while not (app._proxy and app._proxy.is_running):
        time.sleep(0.2)
        waited += 0.2
        if waited >= 10:
            break
    if not (app._proxy and app._proxy.is_running):
        logger.info("--url: proxy not ready after %.1fs, cannot fetch", waited)
        return False

    proxy_host = app._proxy.host or "127.0.0.1"
    proxy_port = app._proxy.port or 8080
    proxy_url = f"http://{proxy_host}:{proxy_port}"

    # Lightpanda binary (third-party, not a pip dep) drives --real now. It
    # executes JS and, with --http-proxy + --ca-cert, sends the real request
    # through OUR MITM proxy so it lands in HTTP History + Target (same as
    # the old Chromium/Playwright path, without the Node/browser stack).
    import pentool.utils.lightpanda as _lp

    # Trust our MITM CA so HTTPS captures work (not just HTTP).
    ca_path = os.path.join(app._cfg.cert_dir, "ca.crt")

    binary = _lp.find_lightpanda_binary()
    if binary is None:
        # Lightpanda is a third-party binary and may be missing from an
        # install. Without it `--url` used to do nothing at all:
        # the project was created, the proxy came up, but history stayed
        # empty — it looked like "interception is broken". Now we fall back to
        # a plain HTTP request through our proxy: no JS runs, but the request
        # lands in history and in the Target tree.
        logger.warning("--url: lightpanda не найден — перехожу на HTTP-фолбэк (без JS)")
        return app._do_http_fallback_fetch(urls, proxy_url, ca_path)

    from pentool.utils.urls import normalize_url

    # A scheme-less `host:port` made Lightpanda fetch something else entirely (the run
    # produced one odd POST and an empty history) — normalise before asking for it.
    cmd = [binary, "fetch"]
    cmd.extend(normalize_url(url) for url in urls)
    cmd += [
        "--dump",
        "html",
        "--http-proxy",
        proxy_url,
        # 3000 ms of extra waiting delayed the first captured request by ~3 s on top of
        # the process start; the page is usable much earlier.
        "--wait-ms",
        "800",
        *lightpanda_args(),
    ]
    if os.path.isfile(ca_path):
        cmd += ["--ca-cert", ca_path]

    logger.info("--url: running lightpanda fetch via subprocess in executor (bin=%s)", binary)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=120,
        )
        logger.info("--url: lightpanda returned rc=%s", result.returncode)
        out = (result.stdout or "").strip()
        err = (result.stderr or "").strip()
        for line in err.splitlines():
            logger.debug("--url: %s", line)
        if result.returncode != 0:
            logger.warning(
                "--url: lightpanda exited %s: %s",
                result.returncode,
                (err.splitlines()[-1] if err else ""),
            )
            return False
        return bool(out)
    except subprocess.TimeoutExpired:
        logger.warning("--url: lightpanda timed out")
        return False
    except Exception as exc:
        logger.warning("--url: lightpanda capture error: %s", exc, exc_info=True)
        return False


def _do_http_fallback_fetch(app: Any, urls: list[str], proxy_url: str, ca_path: str) -> bool:
    """Fetch a URL with a plain HTTP request through our proxy (no browser).

    Needed when Lightpanda is not installed: without it `--real` created not a
    single request, and interception looked broken. We trust our own CA so
    that HTTPS lands in history too.
    """
    import ssl
    import urllib.error
    import urllib.request

    context = ssl.create_default_context(cafile=ca_path) if os.path.isfile(ca_path) else ssl.create_default_context()
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}),
        urllib.request.HTTPSHandler(context=context),
    )
    opener.addheaders = [
        ("User-Agent", f"pentool/{__version__} (real-fetch fallback)"),
        *get_headers().items(),
    ]

    from pentool.utils.urls import normalize_url

    captured = 0
    for url in (normalize_url(u) for u in urls):
        try:
            with opener.open(url, timeout=25) as response:
                response.read(64 * 1024)
            captured += 1
            logger.info("--url: HTTP-фолбэк забрал %s (status=%s)", url, response.status)
        except Exception:
            # Timeout/proxy refusal/certificate — one reason per URL.
            logger.warning("--url: HTTP-фолбэк не смог забрать %s", url, exc_info=True)
    return captured > 0


def _refresh_target_tree(app: Any) -> None:
    try:
        target = app.require_module_screen("target")
        target._refresh_tree()
    except Exception as exc:
        # The Target screen is built lazily: during a --url run it may not exist
        # yet, and that is normal. Telling the norm from "the tree was not
        # refreshed" is only possible through the log entry.
        logger.debug("--url: Target tree not refreshed: %s", exc, exc_info=True)


def _project_path_for_target(app: Any, url: str) -> str:
    """Build a clean .db path for a target URL with a date+time stamp so each
    `pentool --url ...` run creates a fresh, uniquely-named project.

    e.g. ~/.config/pentool/projects/xss-game.appspot.com_20260818_185030.db
    """
    from urllib.parse import urlparse

    host = urlparse(url if "://" in url else f"//{url}").netloc or url
    host_clean = "".join(c if (c.isalnum() or c in "._-") else "_" for c in host).strip(".")
    if not host_clean:
        host_clean = "target"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # The projects dir comes from the config, not from `db_path`: `db_path` points at
    # the project that is open now, so deriving from it nested projects/projects/...
    # deeper on every run. With `--config` the dir lives next to that file (T-024).
    projects_dir = Path(app._cfg.projects_dir)
    projects_dir.mkdir(parents=True, exist_ok=True)
    return str(projects_dir / f"{host_clean}_{stamp}.db")


async def _check_for_updates(app: Any) -> None:
    """Check for a new version in the background. Show notify if an update is available."""
    import asyncio as _asyncio

    await _asyncio.sleep(3.0)  # give the UI time to fully load
    try:
        from pentool.core.updater import check_update_async

        info = await check_update_async()
        if info.has_update:
            app.notify(
                f"New version available: {info.latest_version} — run `pentool update`",
                severity="information",
                timeout=10,
            )
            logger.info("APP: update available: %s", info.latest_version)
    except Exception as exc:
        logger.debug("APP: update check failed: %s", exc, exc_info=True)


async def _check_for_pro_update(app: Any) -> None:
    """Re-download PRO package if newer build published (no-op if no PRO)."""
    import asyncio as _asyncio

    await _asyncio.sleep(4.0)  # after the pip-update check, UI settled
    try:
        from pentool.core.license import check_and_update_pro_package

        result = await check_and_update_pro_package()
        if result.updated:
            app.notify(
                "PRO package updated to the latest build — restart Pentool to use it.",
                severity="information",
                timeout=10,
            )
            logger.info("APP: PRO package updated to a newer build")
        elif result.warning:
            app.notify(result.warning, severity="warning", timeout=15)
            logger.warning("APP: PRO package incompatible: %s", result.warning)
    except Exception as exc:
        logger.debug("APP: PRO update check failed: %s", exc, exc_info=True)
