"""Minimal stdlib-only client for the Pentool team collaboration worker."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://collab.pentool.pro"
ORIGIN = "https://collab.pentool.pro"
_EVENT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://collab.pentool.pro/events")

_SECRET_KEY = re.compile(r"cookie|authorization|token|password|secret|x-api-key", re.I)

_WHITELIST: dict[str, tuple[str, ...]] = {
    "proxy_entry": ("method", "host", "path", "status", "size", "duration_ms", "source"),
    "scanner_finding": ("title", "severity", "location", "type"),
    "scope_add": ("pattern", "host"),
    "scope_remove": ("pattern", "host"),
    "mark_in_progress": ("item_id", "kind"),
    "mark_done": ("item_id", "kind"),
    "presence": ("state",),
}


class CollabError(Exception):
    """Raised when the collaboration worker returns an error response."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        self.status = status
        self.code = code
        super().__init__(message or f"HTTP {status}: {code}")


def collab_enabled() -> bool:
    """Whether the current licence grants the Collaborator (PRO feature `team_collab`).

    The worker enforces the same feature on every /api/collab route; this is the
    local gate so a FREE key is told so before any request leaves the machine.
    Fails closed: a licence that cannot be read grants nothing.
    """
    try:
        from pentool.core.license import get_session_license

        return bool(get_session_license().has_feature("team_collab"))
    except Exception:
        logger.exception("collab: license check failed — collaborator disabled")
        return False


class CollabClient:
    """Synchronous client for the team collaboration API (PRO feature `team_collab`)."""

    def __init__(
        self,
        licence_key: str,
        machine_id: str = "",
        endpoint: str = DEFAULT_ENDPOINT,
        timeout: float = 15.0,
    ) -> None:
        self.licence_key = licence_key
        self.machine_id = machine_id
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    def _require_collab(self) -> None:
        """Refuse create/join unless the current licence carries `team_collab`."""
        if not collab_enabled():
            raise CollabError(
                403,
                "collab_not_enabled",
                "Collaborator requires a PRO licence (feature team_collab)",
            )

    def _request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = self.endpoint + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url += "?" + urllib.parse.urlencode(clean)
        headers = {
            "Authorization": f"Bearer {self.licence_key}",
            "Content-Type": "application/json",
            "Origin": ORIGIN,
        }
        if self.machine_id:
            headers["X-Machine-Id"] = self.machine_id
        data = json.dumps(body).encode("utf-8") if body is not None else None
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            code = "http_error"
            message = ""
            try:
                parsed = json.loads(exc.read().decode("utf-8"))
                if isinstance(parsed, dict):
                    nested = parsed.get("error")
                    if isinstance(nested, dict):
                        nested = nested.get("code")
                    code = str(parsed.get("code") or nested or code)
                    message = str(parsed.get("message") or "")
            except (OSError, ValueError):
                # Malformed/undecodable error body: keep the transport status.
                pass
            raise CollabError(status, code, message) from None
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def create_room(self, name: str = "") -> dict[str, Any]:
        self._require_collab()
        body: dict[str, Any] = {"name": name}
        if self.machine_id:
            body["machine_id"] = self.machine_id
        return self._request("POST", "/api/collab/rooms", body=body)

    def create_invite(self, room_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/collab/rooms/{room_id}/invite")

    def revoke_invite(self, room_id: str, token: str) -> dict[str, Any]:
        return self._request("POST", f"/api/collab/rooms/{room_id}/invite/revoke", body={"token": token})

    def join(self, token: str) -> dict[str, Any]:
        self._require_collab()
        body: dict[str, Any] = {"token": token}
        if self.machine_id:
            body["machine_id"] = self.machine_id
        return self._request("POST", "/api/collab/join", body=body)

    def fetch_events(self, room_id: str, since: int = 0, limit: int = 200) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/api/collab/rooms/{room_id}/events",
            params={"since": since, "limit": limit},
        )

    def post_event(
        self,
        room_id: str,
        type: str,
        payload: dict[str, Any],
        event_id: str | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/api/collab/rooms/{room_id}/events",
            body={
                "event_id": event_id or uuid.uuid4().hex,
                "type": type,
                "payload": mask_payload_for_share(type, payload),
            },
        )

    def leave(self, room_id: str) -> dict[str, Any]:
        return self._request("POST", f"/api/collab/rooms/{room_id}/leave")

    def delete_room(self, room_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/collab/rooms/{room_id}")

    def remove_member(self, room_id: str, member_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/api/collab/rooms/{room_id}/members/{member_id}")


def mask_payload_for_share(type: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Client-side defence-in-depth filter applied before any event leaves the machine."""
    allowed = _WHITELIST.get(type)
    if not allowed:
        return {}
    masked: dict[str, Any] = {}
    for key in allowed:
        if key not in payload:
            continue
        value = payload[key]
        if _SECRET_KEY.search(key):
            masked[key] = "***"
        elif key == "path" and isinstance(value, str):
            masked[key] = value.split("?", 1)[0]
        else:
            masked[key] = value
    return masked


def event_id_for(*parts: Any) -> str:
    """Stable uuid5 hex derived from the parts, used for idempotent event posting."""
    joined = "\x1f".join(str(p) for p in parts)
    return uuid.uuid5(_EVENT_NAMESPACE, joined).hex
