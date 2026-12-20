"""Collab screen — the OAST collaborator: URL, counters and the interactions table.

Design: ``develop/design/oast-collaborator.md`` §5–§6. The screen is deliberately thin:
the two counters come from the project settings key ``oast_counters`` (JSON
``{"sent": int, "received": int}``) and the table is filled by polling
``GET /api/collab/oast/interactions?since=<last_id>`` every 10 seconds.

Nothing here imports the OAST client at module level: the launch path only pays for the
screens the user opens, and the client pulls in urllib + the licence machinery. The
client is built through :func:`_build_client`, which is the seam tests patch instead of
reaching for the network.
"""

from __future__ import annotations

import asyncio
import datetime
import json
from pathlib import Path
from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import DataTable, Static

from pentool.core.logging import get_logger
from pentool.tui.header import HeaderAction, HeaderSpec
from pentool.tui.hotkeys.defaults import COLLAB_BINDINGS
from pentool.tui.markup import esc
from pentool.tui.mixins.safe_query import safe_query_one
from pentool.tui.screens.module_screen import ModuleScreen

logger = get_logger(__name__)

_CSS = (Path(__file__).parent / "screen.tcss").read_text(encoding="utf-8")

#: Project settings key holding the counters (see the design, §5).
COUNTERS_KEY = "oast_counters"

#: Table columns, in the order the design asks for (§6).
COLUMNS: tuple[str, ...] = ("Time", "Method", "Path", "Query", "IP", "UA")

_OFF_STATUS = "OAST collaborator is off — enable it in Settings → Network"
_NO_KEY_STATUS = "OAST collaborator needs an active licence key (Settings → License)"


def _as_count(value: object) -> int:
    """Non-negative int from whatever was stored, or 0."""
    try:
        return max(0, int(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def parse_counters(raw: str | None) -> tuple[int, int]:
    """``(sent, received)`` from the stored JSON; zeros for missing or broken data.

    The setting is written by the scanner (client-side "sent" counter) and read here on
    every mount, so a hand-edited or half-written value must degrade to zeros instead of
    taking the tab down.
    """
    if not raw:
        return 0, 0
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        logger.debug("collab: %s is not valid JSON — showing zeros", COUNTERS_KEY)
        return 0, 0
    if not isinstance(data, dict):
        return 0, 0
    return _as_count(data.get("sent")), _as_count(data.get("received"))


def format_ts(value: object) -> str:
    """``HH:MM:SS`` for an epoch timestamp in seconds or milliseconds; ``-`` otherwise."""
    try:
        ts = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return "-"
    if ts <= 0:
        return "-"
    if ts > 1e11:
        # The worker stores `Date.now()` — milliseconds, not seconds.
        ts /= 1000.0
    try:
        return datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "-"


def row_values(item: dict[str, Any]) -> tuple[str, str, str, str, str, str]:
    """One interaction dict → the six cells of a table row (same order as :data:`COLUMNS`)."""
    return (
        format_ts(item.get("ts")),
        str(item.get("method") or ""),
        str(item.get("path") or ""),
        str(item.get("query") or ""),
        str(item.get("ip") or ""),
        str(item.get("ua") or ""),
    )


def _build_client(licence_key: str) -> Any:
    """The OAST client for *licence_key* (imported here, not at module level)."""
    from pentool.services.oast.client import OastClient

    return OastClient(licence_key)


class CollabScreen(ModuleScreen):
    """OAST collaborator: status, capture URL, Sent/Received counters, interactions."""

    DEFAULT_CSS = _CSS

    BINDINGS = COLLAB_BINDINGS

    #: Seconds between two interaction polls (design §6).
    POLL_INTERVAL = 10.0

    #: Header buttons (see `header_spec`) → methods that run them.
    ACTIONS = {"refresh": "action_refresh"}

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._sent = 0
        self._received = 0
        self._last_id = 0
        self._url = ""
        self._status_text = _OFF_STATUS
        self._poll_timer: Any = None

    # ── Header ────────────────────────────────────────────────────────────────

    def header_spec(self) -> HeaderSpec:
        """A Refresh button plus the two counters, so they are visible from any tab."""
        return HeaderSpec(
            actions=(HeaderAction("refresh", "↻ Refresh"),),
            counters=(f"Sent {self._sent}", f"Recv {self._received}"),
        )

    def action_refresh(self) -> None:
        """Header button / ``r``: poll right now instead of waiting for the timer."""
        self.run_worker(self._poll(), group="collab-poll", exclusive=True)

    # ── Composition ───────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield Static(self._status_text, id="collab-status")
        yield Static("URL: —", id="collab-url")
        with Horizontal(id="collab-counters"):
            yield Static("Sent: 0", id="collab-sent")
            yield Static("Received: 0", id="collab-received")
        yield DataTable(id="collab-table", cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        self._setup_table()
        self._render_all()
        # Counters live in the project database, which is read asynchronously; the
        # screen shows zeros until it answers (a frame later).
        self.run_worker(self._load_counters(), group="collab-counters", exclusive=False)
        self._poll_timer = self.set_interval(self.POLL_INTERVAL, self._poll)

    # ── Project lifecycle (the module is `reloadable`) ─────────────────────────

    async def reload_from_project(self, db_path: str) -> None:
        """Another project was opened: drop the old rows and read its counters."""
        self._reset_state()
        await self._load_counters()
        self._render_all()

    async def reset_for_new_project(self) -> None:
        """A brand-new project: nothing to read yet, so start from zeros."""
        self._reset_state()
        self._render_all()

    async def close_storage(self) -> None:
        """No handle of our own — the project settings service owns the database."""
        return None

    def _reset_state(self) -> None:
        self._sent = 0
        self._received = 0
        self._last_id = 0
        self._url = ""
        table = self._table()
        if table is not None:
            table.clear()

    # ── Counters ──────────────────────────────────────────────────────────────

    async def _load_counters(self) -> None:
        """Read ``oast_counters`` from the project settings and repaint the labels."""
        raw = await self._read_counters_raw()
        self._sent, self._received = parse_counters(raw)
        self._render_counters()
        self.refresh_header()

    async def _read_counters_raw(self) -> str | None:
        db_path = self._get_db_path()
        if not db_path:
            return None
        try:
            from pentool.services.project_settings import get_setting

            return await get_setting(db_path, COUNTERS_KEY, None)
        except Exception:
            # The counters are decoration: a database that cannot be read must not
            # stop the tab from opening. Logged, because "0 / 0" is also what a
            # project with no traffic shows.
            logger.debug("collab: %s not read", COUNTERS_KEY, exc_info=True)
            return None

    # ── Polling ───────────────────────────────────────────────────────────────

    async def _poll(self) -> None:
        """Ask the worker for interactions newer than ``_last_id`` and draw them.

        Runs from the 10-second timer, the header Refresh button and the ``r`` key.
        A hidden screen returns immediately: module screens stay mounted while another
        module is open, and a background tab must not keep calling the network.
        """
        if not self.display:
            return
        client = self._make_client()
        if client is None:
            self._set_status(self._unconfigured_status())
            return
        if not self._url:
            await self._ensure_url(client)
        try:
            result = await asyncio.to_thread(client.fetch_interactions, self._last_id)
        except Exception as exc:  # noqa: BLE001 — any transport failure is "not now"
            logger.debug("collab: interactions poll failed: %s", exc)
            self._set_status(f"⚠ OAST poll failed: {exc}")
            return
        items = result.get("items") if isinstance(result, dict) else None
        if not isinstance(items, list):
            items = []
        last_id = result.get("last_id") if isinstance(result, dict) else None
        if not isinstance(last_id, int):
            last_id = self._last_id
        self._apply_interactions(items, last_id)
        self._set_status(self._ready_status())

    async def _ensure_url(self, client: Any) -> None:
        """Fetch (once) the capture URL the licence owns and show it."""
        try:
            info = await asyncio.to_thread(client.fetch_token)
        except Exception as exc:  # noqa: BLE001 — same as above: show it, do not crash
            logger.debug("collab: token fetch failed: %s", exc)
            self._set_status(f"⚠ OAST token failed: {exc}")
            return
        url = str(info.get("url") or "") if isinstance(info, dict) else ""
        if url:
            self._url = url
            self._render_url()

    def _apply_interactions(self, items: list[Any], last_id: int) -> None:
        """Append *items* to the table and count them into Received.

        Split from :meth:`_poll` so the drawing half can be exercised without a client
        (and so a malformed item can never abort the whole batch).
        """
        table = self._table()
        for item in items:
            if not isinstance(item, dict):
                continue
            if table is not None:
                table.add_row(*row_values(item))
        self._last_id = max(self._last_id, int(last_id))
        # "Received" is the number of interactions the worker has recorded for this
        # token; `last_id` is exactly that (ids are autoincrement), so it wins over
        # whatever the settings file said last time.
        self._received = max(self._received, self._last_id)
        self._render_counters()
        self.refresh_header()

    def _make_client(self) -> Any | None:
        """The OAST client when the collaborator is on and a licence key exists, else None."""
        if not self._oast_enabled():
            return None
        key = self._licence_key()
        if not key:
            return None
        try:
            return _build_client(key)
        except Exception:
            logger.warning("collab: OAST client unavailable", exc_info=True)
            return None

    def _oast_enabled(self) -> bool:
        try:
            from pentool.core.config import get_config

            return bool(getattr(get_config(), "oast_enabled", False))
        except Exception:
            logger.debug("collab: config not readable", exc_info=True)
            return False

    def _licence_key(self) -> str:
        try:
            from pentool.core.license import get_session_license

            info = get_session_license()
            return str(getattr(info, "license_key", "") or "")
        except Exception:
            logger.debug("collab: licence not readable", exc_info=True)
            return ""

    # ── Rendering ─────────────────────────────────────────────────────────────

    def _unconfigured_status(self) -> str:
        return _NO_KEY_STATUS if self._oast_enabled() else _OFF_STATUS

    def _ready_status(self) -> str:
        return f"OAST collaborator on — last id {self._last_id}"

    def _table(self) -> DataTable | None:
        return safe_query_one(self, "#collab-table", DataTable, context="collab.table")

    def _setup_table(self) -> None:
        table = self._table()
        if table is None:
            return
        if not table.columns:
            table.add_columns(*COLUMNS)

    def _render_all(self) -> None:
        self._render_counters()
        self._render_url()
        self._set_status(self._status_text)

    def _render_counters(self) -> None:
        safe_query_one(self, "#collab-sent", Static, lambda w: w.update(f"Sent: {self._sent}"), "collab.sent")
        safe_query_one(
            self,
            "#collab-received",
            Static,
            lambda w: w.update(f"Received: {self._received}"),
            "collab.received",
        )

    def _render_url(self) -> None:
        # The capture URL is a secret (§8) but it is the user's own: shown here, escaped
        # so the token cannot be read as Rich markup.
        text = f"URL: {esc(self._url)}" if self._url else "URL: —"
        safe_query_one(self, "#collab-url", Static, lambda w: w.update(text), "collab.url")

    def _set_status(self, text: str) -> None:
        self._status_text = text
        safe_query_one(self, "#collab-status", Static, lambda w: w.update(text), "collab.status")
