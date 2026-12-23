"""ScanService — orchestrates Spider → ScanEngine → EventBus."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlencode, urlparse, urlunparse

from pentool.api.scanner_api import Finding, ScannerAPI
from pentool.api.spider_api import SpiderAPI
from pentool.core.event_bus import EventBus
from pentool.core.events import (
    FindingDiscovered,
    ScanFinished,
    ScanProgressEvent,
    ScanStarted,
    SpiderFinished,
    UrlCrawled,
)
from pentool.core.logging import get_logger
from pentool.modules.spider import DEFAULT_MAX_DEPTH, DEFAULT_MAX_PAGES, FormField, SpiderForm
from pentool.services.base_service import BaseService
from pentool.utils.auth_headers import extract_auth_headers
from pentool.utils.lightpanda import is_lightpanda_available

logger = get_logger(__name__)


@dataclass
class ScanConfig:
    """Configuration for a single scan run."""

    targets: list[str]
    seed_requests: list = field(default_factory=list)  # list[ParsedRequest]
    check_names: list[str] | None = None
    threads: int = 10
    delay_sec: float = 0.0
    max_rps: float = 0.0
    max_depth: int = DEFAULT_MAX_DEPTH
    max_pages: int = DEFAULT_MAX_PAGES
    db_path: str = ""
    resume: bool = False
    resume_targets: list[str] = field(default_factory=list)
    on_request_sent: Callable | None = None
    scan_tab_uid: str = ""
    scan_session_id: str = ""
    auto_login: bool = False
    login: tuple[str, str] | None = None  # (username, password)
    hybrid_js: bool = False
    on_total_estimate: Callable[[int], None] | None = None
    use_ai: bool = False
    on_ai_action: Callable[[], None] | None = None
    reuse_sitemap: bool = True


class ScanService(BaseService):
    """Orchestrates: Spider → URL collection → ScanEngine → EventBus (no Textual)."""

    def __init__(
        self,
        scanner_api: ScannerAPI,
        spider_api: SpiderAPI,
        event_bus: EventBus | None = None,
        tui_loop: asyncio.AbstractEventLoop | None = None,
        on_log: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(event_bus=event_bus, tui_loop=tui_loop, on_log=on_log)
        self._scanner = scanner_api
        self._spider = spider_api
        self._stop_requested = False
        self._auth_headers: dict = {}

    # ── public API ─────────────────────────────────────────────────────────────

    def request_stop(self) -> None:
        """Request stop (thread-safe)."""
        self._stop_requested = True
        if self._spider is not None:
            self._spider.stop()
        try:
            self._scanner.request_active_stop()
        except Exception:
            logger.debug("ScanService: request_active_stop failed", exc_info=True)

    async def run(self, config: ScanConfig) -> list[Finding]:
        self._stop_requested = False
        from pentool.services.custom_header import load_and_apply

        await load_and_apply(config.db_path)
        from pentool.services.host_limit import load_and_apply as load_host_limit

        await load_host_limit(config.db_path)
        self._emit(
            ScanStarted(
                targets=config.targets,
                checks=config.check_names or [],
                source="scanner",
            )
        )

        await self._record_sitemap_urls(config, list(config.targets), source="scanner")
        from pentool.utils.auth_headers import extract_auth_headers as _extract_auth

        self._auth_headers = {}
        if config.seed_requests and config.seed_requests[0].headers:
            self._auth_headers = _extract_auth(dict(config.seed_requests[0].headers))

        all_scan_targets, all_forms = await self._collect_targets(config)
        if self._stop_requested:
            self._log("[yellow]STOP[/yellow] Scan stopped after crawl.")
            self._emit(ScanFinished(total_findings=0, stopped_early=True, source="scanner"))
            return []

        all_scan_targets = self._filter_targets(all_scan_targets)
        self._log(
            f"[cyan]CRAWL[/cyan] Total: [bold]{len(all_scan_targets)}[/bold] URLs + "
            f"[bold]{len(all_forms)}[/bold] POST forms to test"
        )
        if self._auth_headers:
            self._log(f"[dim]AUTH[/dim] Reusing {len(self._auth_headers)} auth header(s) in active scan")

        self._emit(ScanProgressEvent(done=0, total=len(all_scan_targets), scanning=True, source="scanner"))

        # Optional auto-login when crawl never learned a session.
        if config.auto_login and config.login and not self._auth_headers:
            await self._try_auto_login(config)

        all_findings = await self._run_active_scan(
            config,
            all_scan_targets,
            self._auth_headers,
            post_forms=all_forms,
        )

        self._emit(
            ScanFinished(
                total_findings=len(all_findings),
                stopped_early=self._stop_requested,
                source="scanner",
            )
        )
        return all_findings

    async def _collect_targets(self, config: ScanConfig) -> tuple[list[str], list]:
        """Phase 1: collect scan targets via crawl or resume."""
        all_scan_targets: list[str] = []
        all_forms: list = []

        if config.resume and config.resume_targets:
            all_scan_targets = list(config.resume_targets)
            self._log(
                f"[yellow]RESUME[/yellow] Skipping crawl — using {len(all_scan_targets)} previously discovered URLs"
            )
        else:
            for base_url in config.targets:
                if self._stop_requested:
                    break
                # Reuse SiteMap when it holds discovered paths; else crawl.
                if getattr(config, "reuse_sitemap", True):
                    reused, reused_forms = await self._sitemap_targets_for(config, base_url)
                    if any(urlparse(url).path not in ("", "/") for url in reused):
                        self._log(
                            f"[dim]SiteMap: reusing {len(reused)} URL(s), "
                            f"{len(reused_forms)} POST form(s) for {base_url}[/dim]"
                        )
                        self._send_reused_to_target(base_url, reused)
                        for url in reused:
                            if url not in all_scan_targets:
                                all_scan_targets.append(url)
                        for form in reused_forms:
                            if not any(f.action == form.action for f in all_forms):
                                all_forms.append(form)
                        continue
                # If Target already crawled this host, reuse its results (pages + forms).
                cached = SpiderAPI.get_cached_result(base_url)
                if cached is not None and cached.pages:
                    self._log(
                        f"[dim]Spider: using cached crawl from Target "
                        f"({len(cached.pages)} pages, {len(cached.forms)} forms)[/dim]"
                    )
                    self._append_result_targets(cached, base_url, all_scan_targets, all_forms)
                    continue
                await self._crawl_target(base_url, config, all_scan_targets, all_forms)

        return all_scan_targets, all_forms

    async def _sitemap_urls_for(self, config: ScanConfig, base_url: str) -> list[str]:
        urls, _forms = await self._sitemap_targets_for(config, base_url)
        return urls

    async def _sitemap_targets_for(self, config: ScanConfig, base_url: str) -> tuple[list[str], list[SpiderForm]]:
        """URLs (base + query variants) and reconstructed POST forms from SiteMap."""
        db_path = getattr(config, "db_path", "") or ""
        if not db_path:
            return [], []
        try:
            from pentool.api.target_api import TargetAPI
            from pentool.utils.urls import host_of

            parsed = urlparse(base_url)
            scheme = parsed.scheme or "https"
            authority = (parsed.netloc or "").lower()
            hostname = (parsed.hostname or "").lower()
            if not hostname:
                return [], []
            api = TargetAPI(db_path=db_path)
            try:
                await api.load()
                tree = api.get_tree()
            finally:
                await api.close()
            urls: list[str] = []
            forms: list[SpiderForm] = []
            seen_actions: set[str] = set()
            for host, nodes in tree.items():
                key = str(host).lower()
                if key != authority and host_of(f"{scheme}://{key}") != hostname:
                    continue
                for node in nodes:
                    path = getattr(node, "path", "/") or "/"
                    base = f"{scheme}://{host}{path}"
                    for url in [base] + [f"{base}?{q}" for q in getattr(node, "queries", [])]:
                        if url not in urls:
                            urls.append(url)
                    fields = getattr(node, "form_fields", None) or []
                    if fields and base not in seen_actions:
                        seen_actions.add(base)
                        forms.append(
                            SpiderForm(
                                action=base,
                                method="POST",
                                page_url="",
                                fields=[
                                    FormField(
                                        name=str(f.get("name") or ""),
                                        type=str(f.get("type") or "text"),
                                        value=str(f.get("value") or ""),
                                    )
                                    for f in fields
                                    if isinstance(f, dict)
                                ],
                            )
                        )
            return urls, forms
        except Exception:
            logger.warning("ScanService: project SiteMap not read for %s", base_url, exc_info=True)
            return [], []

    def _send_reused_to_target(self, base_url: str, urls: list[str]) -> None:
        """Announce reused SiteMap URLs so the TUI registers them in the scan tab."""
        for url in urls:
            self._emit(UrlCrawled(url=url, base_target=base_url, source="sitemap"))

    async def _record_sitemap_urls(
        self, config: ScanConfig, urls: list[str], source: str = "spider", forms: list | None = None
    ) -> None:
        """Write crawl results (URLs, queries, POST forms) into the project SiteMap."""
        db_path = getattr(config, "db_path", "") or ""
        if not db_path or (not urls and not forms):
            return
        try:
            from urllib.parse import urlparse

            from pentool.api.target_api import TargetAPI
            from pentool.utils.parser import ParsedRequest

            api = TargetAPI(db_path=db_path)
            try:
                await api.load()
                for url in urls:
                    if not url or not url.startswith(("http://", "https://")):
                        continue
                    api.add_request(ParsedRequest(method="GET", url=url), count=False, source=source)
                    parsed = urlparse(url)
                    host = parsed.netloc
                    if host:
                        api.record_metadata(
                            host,
                            parsed.path or "/",
                            crawled=(source == "spider"),
                        )
                for form in forms or []:
                    action = str(getattr(form, "action", "") or "")
                    fields = getattr(form, "fields", None) or []
                    if (
                        getattr(form, "method", "GET").upper() != "POST"
                        or not action.startswith(("http://", "https://"))
                        or not fields
                    ):
                        continue
                    api.add_request(ParsedRequest(method="POST", url=action), count=False, source=source)
                    parsed = urlparse(action)
                    if parsed.netloc:
                        api.record_metadata(
                            parsed.netloc,
                            parsed.path or "/",
                            form_fields=[
                                {
                                    "name": str(getattr(f, "name", "") or ""),
                                    "type": str(getattr(f, "type", "text") or "text"),
                                    "value": str(getattr(f, "value", "") or ""),
                                }
                                for f in fields
                            ],
                        )
                await api.save()
            finally:
                await api.close()
        except Exception:
            logger.warning("ScanService: crawl results not stored in SiteMap", exc_info=True)

    # Cap variants per path template (?id=1 and ?id=2 share it) to avoid explosion.
    _MAX_VARIANTS_PER_TEMPLATE = 5

    def _filter_targets(self, all_scan_targets: list[str]) -> list[str]:
        """Phase 2: remove static assets and deduplicate by URL template,
        keeping up to _MAX_VARIANTS_PER_TEMPLATE distinct URLs per template."""
        try:
            from pentool.modules.scanner.helpers import is_scannable_url, path_template
        except ModuleNotFoundError:

            def is_scannable_url(u: str) -> bool:
                low = urlparse(u).path.lower()
                return not low.endswith((".png", ".jpg", ".gif", ".svg", ".ico", ".css", ".js", ".pdf", ".zip"))

            def path_template(u: str) -> str:
                return urlparse(u).path

        seen_templates: dict[str, int] = {}
        seen_exact: set[str] = set()
        unique: list[str] = []
        skipped_static = 0
        skipped_dedup = 0

        for t in all_scan_targets:
            if not is_scannable_url(t):
                skipped_static += 1
                continue
            # Exact duplicates are always collapsed regardless of template.
            if t in seen_exact:
                skipped_dedup += 1
                continue
            tmpl = path_template(t)
            count = seen_templates.get(tmpl, 0)
            if count >= self._MAX_VARIANTS_PER_TEMPLATE:
                skipped_dedup += 1
                continue
            seen_exact.add(t)
            seen_templates[tmpl] = count + 1
            unique.append(t)

        if skipped_static or skipped_dedup:
            self._log(
                f"[dim]FILTER[/dim] Skipped [bold]{skipped_static}[/bold] static, "
                f"[bold]{skipped_dedup}[/bold] duplicate templates (cap "
                f"{self._MAX_VARIANTS_PER_TEMPLATE} variants/template)"
            )
        return unique

    async def _try_auto_login(self, config: ScanConfig) -> None:
        """Best-effort session login against the first target (stage 2.3).

        Uses pentool.utils.auth_login.build_session_headers() to submit a
        CSRF-protected login form, then stores the resulting Cookie in
        self._auth_headers so the active phase reuses it. Off by default and
        only runs when the crawl didn't already learn a session.
        """
        if not config.targets or not config.login:
            return
        try:
            from pentool.utils.auth_login import build_session_headers

            username, password = config.login
            base = config.targets[0]
            headers = await build_session_headers(
                url=base,
                username=username,
                password=password,
                use_cache=True,
            )
            if headers:
                self._auth_headers = headers
                self._log(f"[dim]AUTH[/dim] auto-login established session for {base} ({len(headers)} header(s))")
        except Exception as exc:
            logger.warning("ScanService: auto-login failed: %s", exc, exc_info=True)
            self._log(f"[yellow]AUTH[/yellow] auto-login failed: {exc}")

    # Action-URL substrings that signal a state-mutating/security-relevant
    # endpoint. Auto-submitting these as POST could log the user out, delete
    # data, or hit admin panels — so ScanService skips them (stage 2.6 safety).
    _RISKY_FORM_MARKERS = (
        "/logout",
        "/signout",
        "/delete",
        "/remove",
        "/drop",
        "/purge",
        "/reset",
        "/admin",
        "/truncate",
    )

    @staticmethod
    def _is_risky_form_action(action_url: str) -> bool:
        path = urlparse(action_url).path.lower()
        return any(marker in path for marker in ScanService._RISKY_FORM_MARKERS)

    async def _run_active_scan(
        self,
        config: ScanConfig,
        all_scan_targets: list[str],
        auth_headers: dict | None = None,
        post_forms: list | None = None,
    ) -> list[Finding]:
        """Phase 3: run active checks on collected targets, return findings."""
        from pentool.utils.parser import ParsedRequest

        # Reuse any auth/session headers the crawl established, so active
        # probes (and the TechFingerprinter baseline) target the SAME
        # authenticated context instead of being redirected to a login page.
        auth_headers = auth_headers or {}

        findings: list[Finding] = []

        def on_finding(f: Finding) -> None:
            if not self._stop_requested:
                f.scan_tab_uid = config.scan_tab_uid
                f.scan_session_id = config.scan_session_id
                findings.append(f)
                self._emit(FindingDiscovered(finding=f, scan_source="active", source="scanner"))

        def on_progress(done: int, total: int) -> None:
            self._emit(ScanProgressEvent(done=done, total=total, scanning=True, source="scanner"))

        def on_request(url: str, check_name: str, point_name: str = "") -> None:
            pass

        _on_request_sent = getattr(config, "on_request_sent", None)
        _on_total_estimate = getattr(config, "on_total_estimate", None)

        from pentool.core.config import get_config
        from pentool.utils.http_client import get_shared_http_client

        http_client = get_shared_http_client(follow_redirects=True, extra_headers=auth_headers, cfg=get_config())
        self._scanner.configure_engine(
            http_client=http_client,
            concurrency=config.threads,
            request_delay=config.delay_sec,
            max_rps=config.max_rps,
        )

        try:
            if config.seed_requests:
                crawled_reqs = [
                    ParsedRequest(method="GET", url=url, headers=auth_headers, body="")
                    for url in all_scan_targets
                    if not any(sr.url == url for sr in config.seed_requests)
                ]
                all_reqs = list(config.seed_requests) + crawled_reqs
            else:
                all_reqs = [
                    ParsedRequest(method="GET", url=url, headers=auth_headers, body="") for url in all_scan_targets
                ]

            # Auto-submit safe POST forms with default field values.
            _form_reqs: list = []
            for form in post_forms or []:
                try:
                    action = getattr(form, "action", "")
                    fields = getattr(form, "fields", []) or []
                    if not action.startswith("http") or not fields:
                        continue
                    if self._is_risky_form_action(action):
                        self._log(f"[dim]FORM[/dim] skip POST {action} (destructive action)")
                        continue
                    body = urlencode([(f.name, f.value or "test") for f in fields])
                    _form_reqs.append(
                        ParsedRequest(
                            method="POST",
                            url=action,
                            headers=auth_headers,
                            body=body,
                        )
                    )
                except Exception:
                    logger.debug("ScanService: POST form skipped (bad form data)", exc_info=True)
                    continue
            if _form_reqs:
                all_reqs = all_reqs + _form_reqs

            self._log(f"[bold green]SCAN[/bold green] Running active checks on [bold]{len(all_reqs)}[/bold] requests…")

            # Fingerprint capture for the parallel AIWorker.
            _collected_tech: list | None = []
            _tech_ready = asyncio.Event()  # AIWorker waits for this Event before WAF steps

            def _on_fingerprint(tp) -> None:
                _collected_tech.clear()
                _collected_tech.append(tp)
                _tech_ready.set()  # signal to AIWorker

            logger.info(
                "ACTIVE_SCAN: targets=%d reqs=%d checks=%s threads=%d delay=%.2fs max_rps=%.1f use_ai=%s resume=%s",
                len(all_scan_targets),
                len(all_reqs),
                config.check_names or "all",
                config.threads,
                config.delay_sec,
                config.max_rps,
                getattr(config, "use_ai", False),
                config.resume,
            )

            # Parallel AIWorker: generated payloads flow through queues.
            ai_payload_queue: asyncio.Queue | None = None
            waf_bypass_queue: asyncio.Queue | None = None
            ai_discovered_urls = []
            ai_task = None
            if getattr(config, "use_ai", False):
                from pentool.services.ai.factory import ensure_backend as _ensure_ab

                _backend = await _ensure_ab(_force=True)
                logger.info("AIWORKER: prepare use_ai=True backend=%s", _backend)
                if _backend is not None:
                    try:
                        from pentool.modules.scanner.ai_worker import AIWorker

                        ai_payload_queue = asyncio.Queue()
                        waf_bypass_queue = asyncio.Queue()

                        def _ai_log(msg: str) -> None:
                            self._log(msg)

                        def _ai_action() -> None:
                            _on_ai_action = getattr(config, "on_ai_action", None)
                            if _on_ai_action:
                                _on_ai_action()

                        # AIWorker found a new endpoint → re-crawl + scan
                        _discovered_for_scan: list[str] = []

                        async def _on_ai_endpoint(url: str) -> None:
                            if url in _discovered_for_scan:
                                return
                            _discovered_for_scan.append(url)
                            self._log(f"[dim]AI endpoint: {url} — crawling[/dim]")
                            try:
                                extra_targets: list[str] = []
                                extra_forms: list = []
                                await self._crawl_target(url, config, extra_targets, extra_forms)
                                if extra_targets:
                                    self._log(f"[green]AI: crawled {len(extra_targets)} page(s) from {url}[/green]")
                            except Exception as exc:
                                logger.debug("AI endpoint crawl error: %s", exc, exc_info=True)

                        worker = AIWorker(
                            target_urls=all_scan_targets,
                            on_log=_ai_log,
                            on_ai_action=_ai_action,
                            on_endpoint=_on_ai_endpoint,
                            tech_profile=_collected_tech[0] if _collected_tech else None,
                            payload_queue=ai_payload_queue,
                            tech_ready_event=_tech_ready,
                            shared_techref=_collected_tech,
                        )
                        worker._waf_bypass_queue = waf_bypass_queue
                        ai_task = asyncio.create_task(worker.run())
                        logger.info("AIWORKER: task created")
                    except Exception as exc:
                        logger.warning("AIWorker init failed: %s", exc, exc_info=True)
                        self._log(f"[red]AIWorker init error: {exc}[/red]")
                else:
                    logger.info("AIWORKER: skipped — backend not available")

            active_findings = await self._scanner.run_active_on_requests(
                seed_requests=all_reqs,
                check_names=config.check_names,
                on_finding=on_finding,
                on_progress=on_progress,
                on_request=on_request,
                on_request_sent=_on_request_sent,
                resume=config.resume,
                on_total_estimate=_on_total_estimate,
                on_fingerprint=_on_fingerprint,
                ai_payload_queue=ai_payload_queue,
                waf_bypass_queue=waf_bypass_queue,
            )

            if ai_task is not None:
                try:
                    ai_discovered_urls = await asyncio.wait_for(ai_task, timeout=30.0) or []
                    logger.info("AIWORKER: done discovered=%d", len(ai_discovered_urls))
                except asyncio.TimeoutError:
                    ai_task.cancel()
                    logger.warning("AIWORKER: timed out after 5s, cancelled")
                except Exception as exc:
                    logger.warning("AIWORKER: result error: %s", exc, exc_info=True)
                if ai_discovered_urls:
                    self._log(f"[green]AI: added {len(ai_discovered_urls)} discovered URL(s) to scan results[/green]")
            for f in active_findings:
                f.scan_tab_uid = config.scan_tab_uid
                f.scan_session_id = config.scan_session_id
            all_findings = list({id(f): f for f in findings + active_findings}.values())
        finally:
            await http_client.close()

        if not self._stop_requested:
            await self._scanner.save_findings(all_findings)

        if config.db_path:
            try:
                from pentool.services.oast import counters

                last_oob = getattr(self._scanner, "last_oob_interaction_id", None)
                if last_oob is None:
                    try:
                        from pentool.modules.scanner import oob as oob_module

                        last_oob = getattr(oob_module.get_oob_helper(), "last_id", 0)
                    except Exception:
                        logger.debug("ScanService: OOB last_id unavailable", exc_info=True)
                        last_oob = 0
                    try:
                        self._scanner.last_oob_interaction_id = last_oob
                    except Exception:
                        logger.debug("ScanService: OOB last_id not attachable", exc_info=True)
                await counters.flush(
                    config.db_path,
                    sent_add=counters.take_pending_sent(),
                    received=int(last_oob or 0),
                )
            except Exception:
                logger.warning("ScanService: OAST counters flush failed", exc_info=True)

        return all_findings

    # ── private methods ────────────────────────────────────────────────────────

    def _append_result_targets(self, result, base_url: str, all_scan_targets: list[str], all_forms: list) -> None:
        """Append base/pages/forms/endpoints from a SpiderResult (crawl or cached)."""
        base_host = urlparse(base_url).netloc
        if base_url not in all_scan_targets:
            all_scan_targets.append(base_url)
        for page in result.pages:
            phost = urlparse(page).netloc
            if (phost == base_host or not phost) and page not in all_scan_targets:
                all_scan_targets.append(page)
                self._emit(UrlCrawled(url=page, base_target=base_url, source="spider"))
        for form in result.forms:
            form_url = form.action
            if not form_url.startswith("http"):
                continue
            fhost = urlparse(form_url).netloc
            if fhost != base_host and fhost:
                continue
            if form.method.upper() == "GET" and form.fields:
                params = {f.name: f.value or "test" for f in form.fields}
                form_target = urlunparse(urlparse(form_url)._replace(query=urlencode(params)))
                if form_target not in all_scan_targets:
                    all_scan_targets.append(form_target)
                    self._emit(UrlCrawled(url=form_target, base_target=base_url, source="spider"))
            elif form.method.upper() == "POST":
                all_forms.append(form)
                if form_url not in all_scan_targets:
                    all_scan_targets.append(form_url)
                    self._emit(UrlCrawled(url=form_url, base_target=base_url, source="spider"))
        for ep in result.endpoints:
            ep_host = urlparse(ep.url).netloc
            if ep.url.startswith("http") and (ep_host == base_host or not ep_host) and ep.url not in all_scan_targets:
                all_scan_targets.append(ep.url)
                self._emit(UrlCrawled(url=ep.url, base_target=base_url, source="spider"))

    async def _crawl_target(
        self,
        base_url: str,
        config: ScanConfig,
        all_scan_targets: list[str],
        all_forms: list,
    ) -> None:
        """Crawl a single target, populate all_scan_targets and all_forms."""
        try:
            parsed = urlparse(base_url)
            # Strip standard ports from netloc
            if parsed.port == 443 and parsed.scheme == "https":
                base_url = urlunparse(parsed._replace(netloc=parsed.hostname))
            elif parsed.port == 80 and parsed.scheme == "http":
                base_url = urlunparse(parsed._replace(netloc=parsed.hostname))

            # Pass auth headers (Cookie, Authorization) from seed_requests — explicit
            # ones win; Proxy-discovered sessions are a fallback in utils/auth_headers.py.
            auth_headers: dict = {}
            if config.seed_requests:
                raw_hdrs = dict(config.seed_requests[0].headers or {})
                auth_headers = extract_auth_headers(raw_hdrs)
            result = await self._spider.crawl(
                base_url,
                extra_headers=auth_headers,
                db_path=config.db_path,
                use_cache=True,
            )
            # Guard against an unexpected return shape (older spiders could
            # return a bare list instead of a SpiderResult). Fail silently but
            # stop here — a crawl returning a list has no pages/endpoints to use.
            if not hasattr(result, "pages"):
                logger.warning(
                    "ScanService._crawl_target: unexpected crawl return type %s — skipping target",
                    type(result).__name__,
                )
                return
            # Carry the headers the crawler actually used (Proxy-discovered
            # session + seed) into the active phase via _auth_headers.
            if getattr(result, "auth_headers", None):
                self._auth_headers = dict(result.auth_headers)

            # Hybrid JS crawl: optional Lightpanda fallback for thin static pages.
            if (
                getattr(config, "hybrid_js", False)
                and is_lightpanda_available()
                and not self._stop_requested
                and len(getattr(result, "pages", [])) < 2
            ):
                try:
                    from pentool.api.spider_api import SpiderAPI, SpiderConfig

                    js_spider = SpiderAPI(config=SpiderConfig(js_render=True))
                    js_result = await js_spider.crawl(
                        base_url,
                        extra_headers=auth_headers,
                        db_path=config.db_path,
                    )
                    if js_result and js_result.pages:
                        self._log(
                            f"[dim]JS[/dim] hybrid crawl recovered {len(js_result.pages)} extra page(s) from {base_url}"
                        )
                        result.pages = list(dict.fromkeys(list(result.pages) + list(js_result.pages)))
                        result.endpoints = list(result.endpoints) + [
                            e for e in js_result.endpoints if not any(x.url == e.url for x in result.endpoints)
                        ]
                        # JS crawl may have learned a session too.
                        if getattr(js_result, "auth_headers", None):
                            self._auth_headers = dict(js_result.auth_headers)
                except Exception as exc:
                    logger.warning("ScanService: hybrid JS crawl failed: %s", exc, exc_info=True)
                    self._log(f"[dim]JS crawl warn:[/dim] {exc}")

            self._log(
                f"[cyan]CRAWL[/cyan] {base_url} → "
                f"{len(result.pages)} pages, "
                f"{len(result.forms)} forms, "
                f"{len(result.endpoints)} endpoints, "
                f"{len(result.js_files)} JS files"
            )

            # Emit SpiderFinished for subscribers
            self._emit(
                SpiderFinished(
                    base_url=base_url,
                    pages_count=len(result.pages),
                    forms_count=len(result.forms),
                    endpoints_count=len(result.endpoints),
                    source="spider",
                )
            )

            self._append_result_targets(result, base_url, all_scan_targets, all_forms)
            await self._record_sitemap_urls(config, list(all_scan_targets), forms=result.forms)

        except Exception as exc:
            logger.warning("ScanService._crawl_target error for %s: %s", base_url, exc, exc_info=True)
            self._log(f"[yellow]CRAWL warn:[/yellow] {exc}")
            if base_url not in all_scan_targets:
                all_scan_targets.append(base_url)
