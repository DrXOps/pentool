"""Typed application events for the Event Bus."""

from __future__ import annotations

import copy
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AppEvent:
    """Base class for all events."""

    timestamp: float = field(default_factory=time.time)
    source: str = ""  # source module name, for debugging

    def for_history(self) -> "AppEvent":
        """Return lightweight copy for ring buffer (strip heavy payloads)."""
        return self


# ── Activity events (what is running right now) ───────────────────────────────


@dataclass
class ActivityChanged(AppEvent):
    """A background process started or stopped.

    Emitted by `pentool.core.activity.ActivityState` whenever a tracked module changes
    state; the status-bar activity strip repaints from it instead of polling every module
    once a second.
    """

    module: str = ""  # "proxy" | "spider" | "scanner" | "intruder" | "recon" | "ai"
    active: bool = False


# ── Scanner events ─────────────────────────────────────────────────────────────


@dataclass
class ScanStarted(AppEvent):
    """Scan started."""

    targets: list[str] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)


@dataclass
class ScanFinished(AppEvent):
    """Scan finished (normally or by stop)."""

    total_findings: int = 0
    stopped_early: bool = False


@dataclass
class ScanProgressEvent(AppEvent):
    """Scan progress."""

    done: int = 0
    total: int = 0
    scanning: bool = True


@dataclass
class FindingDiscovered(AppEvent):
    """Finding discovered by active/passive scanner.

    for_history() strips heavy request/response bodies to limit ring buffer memory.
    """

    finding: Any = None
    scan_source: str = "active"  # "active" | "passive"

    def for_history(self) -> "FindingDiscovered":
        f = self.finding
        if f is None:
            return self
        stripped = copy.copy(f)
        try:
            stripped.request_raw = ""
            stripped.response_raw = ""
        except Exception:
            pass
        return FindingDiscovered(
            timestamp=self.timestamp,
            source=self.source,
            finding=stripped,
            scan_source=self.scan_source,
        )


# ── Spider events ──────────────────────────────────────────────────────────────


@dataclass
class UrlCrawled(AppEvent):
    """Spider found a new URL."""

    url: str = ""
    base_target: str = ""


@dataclass
class SpiderFinished(AppEvent):
    """Crawling finished."""

    base_url: str = ""
    pages_count: int = 0
    forms_count: int = 0
    endpoints_count: int = 0


# ── Recon events ───────────────────────────────────────────────────────────────


@dataclass
class ReconDiscovered(AppEvent):
    """The AI discovery screen verified a new endpoint and put it in the site map.

    Published by the PRO Recon runner (duck-typed on the FREE side), consumed by the
    app: the Target tree badges the node and a "recon only" filter can show nothing
    else; the Dashboard feed reports the find. The site map itself is written by the
    publisher — this event is about telling the UI, so a headless run stays quiet.
    """

    host: str = ""
    path: str = ""
    method: str = "GET"
    source: str = "recon"


# ── Intruder events ────────────────────────────────────────────────────────────


@dataclass
class IntruderResultAdded(AppEvent):
    """Result of a single attack request received."""

    result: Any = None  # IntruderResult


@dataclass
class IntruderFinished(AppEvent):
    """Attack finished."""

    total_results: int = 0
    stopped_early: bool = False


# ── Proxy events ───────────────────────────────────────────────────────────────


@dataclass
class ProxyRequestCaptured(AppEvent):
    """Proxy intercepted a new request.

    for_history() strips heavy request obj to limit ring buffer memory.
    """

    request_id: str = ""
    method: str = ""
    url: str = ""
    host: str = ""
    request: Any = None  # InterceptedRequest

    def for_history(self) -> "ProxyRequestCaptured":
        if self.request is None:
            return self
        return ProxyRequestCaptured(
            timestamp=self.timestamp,
            source=self.source,
            request_id=self.request_id,
            method=self.method,
            url=self.url,
            host=self.host,
            request=None,
        )


@dataclass
class ProxyRequestCompleted(AppEvent):
    """Proxy request completed (response received). for_history() strips heavy payload."""

    request_id: str = ""
    status_code: int = 0
    request: Any = None  # InterceptedRequest

    def for_history(self) -> "ProxyRequestCompleted":
        if self.request is None:
            return self
        return ProxyRequestCompleted(
            timestamp=self.timestamp,
            source=self.source,
            request_id=self.request_id,
            status_code=self.status_code,
            request=None,
        )


# Alias for backward compatibility: Sequencer subscribes to this event
ProxyRequestDoneEvent = ProxyRequestCompleted


# ── Target / SiteMap events ────────────────────────────────────────────────────


@dataclass
class TargetUrlAdded(AppEvent):
    """URL added to SiteMap/Target."""

    url: str = ""
    host: str = ""


# ── Project events ─────────────────────────────────────────────────────────────


@dataclass
class ProjectSaved(AppEvent):
    """Project saved."""

    path: str = ""


@dataclass
class ProjectLoaded(AppEvent):
    """Project loaded."""

    path: str = ""
    findings_count: int = 0
    history_count: int = 0


# ── Scanner passive events ─────────────────────────────────────────────────────


@dataclass
class PassiveScanToggled(AppEvent):
    """Passive scan toggled on/off."""

    enabled: bool = False


@dataclass
class AiModeChanged(AppEvent):
    """Global AI master-switch toggled. emitted when ai_enabled changes.

    Each module subscribes to this and hides/shows its AI-specific UI.
    """

    enabled: bool = False


# ── WebSocket events ───────────────────────────────────────────────────────────


@dataclass
class WebSocketFrameEvent(AppEvent):
    """Intercepted WebSocket frame (single message).

    direction: "client->server" or "server->client"
    opcode:    0x1=text, 0x2=binary, 0x8=close, 0x9=ping, 0xA=pong
    payload:   frame body (already unmasked)
    """

    request_id: str = ""  # ID of the parent WS connection (upgrade request)
    direction: str = ""  # "client->server" | "server->client"
    opcode: int = 0x1  # 1=text, 2=binary, 8=close, 9=ping, 10=pong
    payload: bytes = field(default_factory=bytes)
    payload_text: str = ""  # UTF-8 decoded payload (for text frames)
