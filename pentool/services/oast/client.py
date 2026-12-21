"""Minimal stdlib-only client for the Pentool OAST collaborator worker."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_ENDPOINT = "https://collab.pentool.pro"


class OastError(Exception):
    """Raised when the OAST collaborator worker returns an error response."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        self.status = status
        self.code = code
        super().__init__(message or f"HTTP {status}: {code}")


class OastClient:
    """Synchronous client for the OAST API (authenticated with the licence key).

    The licence key only ever travels in the Authorization header; it is never
    logged. The capture token is the secret in the capture URL, not an API
    credential (POST /token and GET /interactions both use the licence key).
    """

    def __init__(
        self,
        licence_key: str,
        endpoint: str = DEFAULT_ENDPOINT,
        timeout: float = 5.0,
        machine_id: str = "",
    ) -> None:
        self.licence_key = licence_key
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.machine_id = machine_id

    def _machine_id(self) -> str:
        if self.machine_id:
            return self.machine_id
        try:
            from pentool.core.license import get_machine_id

            return get_machine_id()
        except Exception:
            logger.debug("oast: machine id unavailable", exc_info=True)
            return ""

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
            "Accept": "application/json",
        }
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
            raise OastError(status, code, message) from None
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def fetch_token(self) -> dict[str, Any]:
        """POST /api/collab/oast/token -> { token, url }."""
        body: dict[str, Any] = {"machine_id": self._machine_id()}
        result = self._request("POST", "/api/collab/oast/token", body=body)
        return {"token": str(result.get("token") or ""), "url": str(result.get("url") or "")}

    def fetch_interactions(self, since: int = 0) -> dict[str, Any]:
        """GET /api/collab/oast/interactions?since=N -> { items, last_id }."""
        result = self._request(
            "GET",
            "/api/collab/oast/interactions",
            params={"since": int(since)},
        )
        items = result.get("items")
        if not isinstance(items, list):
            items = []
        last_id = result.get("last_id", since)
        if not isinstance(last_id, int):
            last_id = since
        return {"items": items, "last_id": last_id}
