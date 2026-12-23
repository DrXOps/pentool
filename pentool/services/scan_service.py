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
from pentool.utils.scope import url_in_scope

logger = get_logger(__name__)


@dataclass
class ScanConfig:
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
        self._scope_rules: list[str] = []
        self._scope_skipped = 0

    def request_stop(self) -> None:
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
        self._scope_rules = await self._prepare_scope(config)
        self._scope_skipped = 0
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
        all_scan_targets: list[str] = []
        all_forms: list = []
        if not self._scope_rules:
            self._scope_rules = list({(urlparse(u).netloc or "").lower() for u in config.targets} - {""})

        if config.resume and config.resume_targets:
            all_scan_targets = list(config.resume_targets)
            self._log(
                f"[yellow]RESUME[/yellow] Skipping crawl — using {len(all_scan_targets)} previously discovered URLs"
            )
        else:
            for base_url in config.targets:
                if self._stop_requested:
                    break
                if getattr(config, "reuse_sitemap", True):
                    reused, reused_forms = await self._sitemap_targets_for(config, base_url)
                    if any(urlparse(url).path not in ("", "/") for url in reused):
                        self._log(
                            f"[dim]SiteMap: reusing {len(reused)} URL(s), {len(reused_forms)} POST form(s) for {base_url}[/dim]"
                        )
                        self._send_reused_to_target(base_url, reused)
                        for url in reused:
                            if not url_in_scope(url, self._scope_rules):
                                self._scope_skipped += 1
                                continue
                            if url not in all_scan_targets:
                                all_scan_targets.append(url)
                        for form in reused_forms:
                            if not url_in_scope(form.action, self._scope_rules):
                                self._scope_skipped += 1
                                continue
                            if not any(f.action == form.action for f in all_forms):
                                all_forms.append(form)
                        continue
                cached = SpiderAPI.get_cached_result(base_url)
                if cached is not None and cached.pages:
                    self._log(
                        f"[dim]Spider: using cached crawl from Target "
                        f"({len(cached.pages)} pages, {len(cached.forms)} forms)[/dim]"
                    )
                    self._append_result_targets(cached, base_url, all_scan_targets, all_forms)
                    continue
                if SpiderAPI.has_cached_result(base_url):
                    cached_pages = SpiderAPI.get_cached_pages(base_url)
                    self._log(f"[dim]Spider: using cached pages from Target crawl ({len(cached_pages)} pages)[/dim]")
                    for page_url in cached_pages:
                        if not url_in_scope(page_url, self._scope_rules):
                            self._scope_skipped += 1
                            continue
                        if page_url not in all_scan_targets:
                            all_scan_targets.append(page_url)
                    continue
                await self._crawl_target(base_url, config, all_scan_targets, all_forms)

        return all_scan_targets, all_forms

    async def _sitemap_urls_for(self, config: ScanConfig, base_url: str) -> list[str]:
        urls, _forms = await self._sitemap_targets_for(config, base_url)
        return urls

    async def _sitemap_targets_for(self, config: ScanConfig, base_url: str) -> tuple[list[str], list[SpiderForm]]:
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
                    self._scope_skipped += 1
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
        for url in urls:
            self._emit(UrlCrawled(url=url, base_target=base_url, source="sitemap"))

    async def _record_sitemap_urls(
        self, config: ScanConfig, urls: list[str], source: str = "spider", forms: list | None = None
    ) -> None:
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
                    if not url_in_scope(action, self._scope_rules):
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

    async def _prepare_scope(self, config: ScanConfig) -> list[str]:
        urls = list(config.targets) + [r.url for r in config.seed_requests or [] if getattr(r, "url", None)]
        fallback = [r for r in dict.fromkeys((urlparse(u).netloc or "").lower() for u in urls) if r]
        db_path = getattr(config, "db_path", "") or ""
        if not db_path:
            logger.warning("ScanService: project scope unavailable — using explicit target scope")
            return fallback
        try:
            from pentool.api.target_api import TargetAPI

            api = TargetAPI(db_path=db_path)
            try:
                await api.load()
                for url in urls:
                    parsed = urlparse(url)
                    host = parsed.netloc or parsed.hostname or ""
                    if not host:
                        continue
                    api.set_in_scope(host, True)
                    self._log(f"[dim]AUTO-SCOPE[/dim] {host}")
                await api.save()
                rules = api.get_scope_rules()
                return rules + [r for r in fallback if r not in rules]
            finally:
                await api.close()
        except Exception:
            logger.warning("ScanService: project scope unavailable — using explicit target scope", exc_info=True)
            return fallback

    _MAX_VARIANTS_PER_TEMPLATE = 5

    def _filter_targets(self, all_scan_targets: list[str]) -> list[str]:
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
        skipped_scope = 0
        rules = self._scope_rules or list({(urlparse(u).netloc or "").lower() for u in all_scan_targets} - {""})

        for t in all_scan_targets:
            if not url_in_scope(t, rules):
                skipped_scope += 1
                continue
            if not is_scannable_url(t):
                skipped_static += 1
                continue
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
        total_scope = skipped_scope + self._scope_skipped
        if total_scope:
            self._log(f"[dim]SCOPE[/dim] skipped {total_scope} out-of-scope URL(s)")
        return unique

    async def _try_auto_login(self, config: ScanConfig) -> None:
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
        from pentool.utils.parser import ParsedRequest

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
        if not self._scope_rules:
            self._scope_rules = list({(urlparse(u).netloc or "").lower() for u in config.targets} - {""})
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

                        _discovered_for_scan: list[str] = []

                        async def _on_ai_endpoint(url: str) -> None:
                            if url in _discovered_for_scan:
                                return
                            if not url_in_scope(url, self._scope_rules):
                                self._scope_skipped += 1
                                self._log(f"[dim]SCOPE[/dim] skipped out-of-scope AI endpoint {url}")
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

        await self._scanner.save_findings(all_findings)

        if config.db_path:
            try:
                from pentool.services.oast import counters

                last_oob = getattr(self._scanner, "last_oob_interaction_id", None)
                fallback = 0
                try:
                    from pentool.modules.scanner import oob as oob_module

                    fallback = int(getattr(oob_module.get_oob_helper(), "last_id", 0) or 0)
                except Exception:
                    logger.debug("ScanService: OOB cursor unavailable", exc_info=True)
                fresh = max(int(last_oob or 0), fallback)
                await counters.flush(config.db_path, received=fresh if fresh > 0 else None)
            except Exception:
                logger.warning("ScanService: OAST counters flush failed", exc_info=True)

        return all_findings

    def _append_result_targets(self, result, base_url: str, all_scan_targets: list[str], all_forms: list) -> None:
        scope_rules = self._scope_rules or [(urlparse(base_url).netloc or "").lower()]
        if base_url not in all_scan_targets:
            all_scan_targets.append(base_url)
        for page in result.pages:
            if urlparse(page).netloc and not url_in_scope(page, scope_rules):
                self._scope_skipped += 1
                continue
            if page not in all_scan_targets:
                all_scan_targets.append(page)
                self._emit(UrlCrawled(url=page, base_target=base_url, source="spider"))
        for form in result.forms:
            form_url = form.action
            if not form_url.startswith("http"):
                continue
            if not url_in_scope(form_url, scope_rules):
                self._scope_skipped += 1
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
            if not ep.url.startswith("http"):
                continue
            if not url_in_scope(ep.url, scope_rules):
                self._scope_skipped += 1
                continue
            if ep.url not in all_scan_targets:
                all_scan_targets.append(ep.url)
                self._emit(UrlCrawled(url=ep.url, base_target=base_url, source="spider"))

    async def _crawl_target(
        self,
        base_url: str,
        config: ScanConfig,
        all_scan_targets: list[str],
        all_forms: list,
    ) -> None:
        try:
            parsed = urlparse(base_url)
            if parsed.port == 443 and parsed.scheme == "https":
                base_url = urlunparse(parsed._replace(netloc=parsed.hostname))
            elif parsed.port == 80 and parsed.scheme == "http":
                base_url = urlunparse(parsed._replace(netloc=parsed.hostname))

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
            if not hasattr(result, "pages"):
                logger.warning(
                    "ScanService._crawl_target: unexpected crawl return type %s — skipping target",
                    type(result).__name__,
                )
                return
            if getattr(result, "auth_headers", None):
                self._auth_headers = dict(result.auth_headers)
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
