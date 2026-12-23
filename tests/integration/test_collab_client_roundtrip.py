"""Integration test: the real CollabClient against a local stub of the collab worker.

Pins the wire contract (routes, JSON bodies, auth header) end to end. Only the licence gate is patched.
"""

from __future__ import annotations

import http.server
import json
import threading
from typing import Any

import pytest

from pentool.services.collab.client import CollabClient

# Fake local key: never a real credential, only used to check header/query hygiene.
LICENCE_KEY = "pt_test_fake_key_9f3a"
ROOM_ID = "r1"
EVENTS_ROUTE = f"/api/collab/rooms/{ROOM_ID}/events"
# Whitelisted keys for `proxy_entry`, per the client-side share filter.
ALLOWED_KEYS = {"method", "host", "path", "status", "size", "duration_ms", "source"}
POST_ROUTES = {
    "/api/collab/rooms": {"room_id": ROOM_ID, "invite": "tok"},
    f"/api/collab/rooms/{ROOM_ID}/invite": {"token": "tok", "invite": "tok"},
    "/api/collab/join": {"room_id": ROOM_ID, "member_id": "m1"},
    EVENTS_ROUTE: {"seq": 2},
}
STORED_EVENT = {"seq": 1, "type": "proxy_entry", "payload": {"method": "GET", "host": "example.com"}}
# Extra secret-ish keys and a `?token=1` path the client must scrub before sending.
RAW_PAYLOAD: dict[str, Any] = {
    "method": "POST",
    "host": "example.com",
    "path": "/api/login?token=1",
    "status": 200,
    "size": 512,
    "duration_ms": 12,
    "source": "proxy",
    "cookie": "session=abc",
    "authorization": "Bearer nope",
    "x-api-key": "leak",
    "password": "hunter2",  # pragma: allowlist secret
    "request_body": "password=hunter2",
    "unknown": "dropped",  # pragma: allowlist secret
}


class _StubHandler(http.server.BaseHTTPRequestHandler):
    """Answers with the collab worker's shapes and records every request."""

    def log_message(self, *args: object) -> None:
        return None  # keep pytest output clean

    def _reply(self, status: int, body: dict[str, Any]) -> None:
        # Record before answering: the raw request target keeps any query string.
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        self.server.requests.append(
            {
                "method": self.command,
                "path": self.path,  # type: ignore[attr-defined]
                "headers": dict(self.headers),
                "body": json.loads(raw) if raw else None,
            }
        )
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:  # noqa: N802 (http.server naming)
        known = self.path in POST_ROUTES
        self._reply(200 if known else 404, POST_ROUTES.get(self.path, {"code": "not_found"}))

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        known = self.path.startswith(EVENTS_ROUTE)
        body = {"events": [STORED_EVENT], "last_seq": 1} if known else {"code": "not_found"}
        self._reply(200 if known else 404, body)


@pytest.fixture
def stub(monkeypatch):
    """Stub worker on an ephemeral loopback port, with team_collab granted locally."""
    monkeypatch.setattr("pentool.services.collab.client.collab_enabled", lambda: True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    server.daemon_threads = True
    server.requests = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", server.requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _roundtrip(endpoint: str) -> dict[str, Any]:
    """Drive create -> invite -> join -> post -> fetch with the real client."""
    client = CollabClient(licence_key=LICENCE_KEY, endpoint=endpoint, timeout=5.0)
    room = client.create_room("test room")
    invite = client.create_invite(room["room_id"])
    return {
        "room": room,
        "invite": invite,
        "join": client.join(invite["token"]),
        "post": client.post_event(room["room_id"], "proxy_entry", dict(RAW_PAYLOAD)),
        "events": client.fetch_events(room["room_id"], since=0),
    }


def test_roundtrip_responses_match_the_worker_contract(stub) -> None:
    endpoint, recorded = stub
    out = _roundtrip(endpoint)

    assert out["room"] == {"room_id": ROOM_ID, "invite": "tok"}
    assert out["invite"]["token"] == "tok"
    assert out["join"] == {"room_id": ROOM_ID, "member_id": "m1"}
    assert out["post"] == {"seq": 2}
    assert out["events"] == {"events": [STORED_EVENT], "last_seq": 1}
    # All five calls reached the stub, in order, on the documented routes.
    assert [(r["method"], r["path"].split("?")[0]) for r in recorded] == [
        ("POST", "/api/collab/rooms"),
        ("POST", f"/api/collab/rooms/{ROOM_ID}/invite"),
        ("POST", "/api/collab/join"),
        ("POST", EVENTS_ROUTE),
        ("GET", EVENTS_ROUTE),
    ]


def test_posted_payload_is_masked_before_it_leaves_the_client(stub) -> None:
    endpoint, recorded = stub
    _roundtrip(endpoint)
    post = next(r for r in recorded if r["method"] == "POST" and r["path"] == EVENTS_ROUTE)
    sent = post["body"]["payload"]

    assert post["body"]["type"] == "proxy_entry"
    assert set(sent) <= ALLOWED_KEYS, f"non-whitelisted keys sent: {set(sent) - ALLOWED_KEYS}"
    assert sent["path"] == "/api/login", "the query string must be stripped from the path"
    assert sent["method"] == "POST" and sent["host"] == "example.com" and sent["status"] == 200
    wire = json.dumps(post["body"])
    for secret in ("token=1", "session=abc", "hunter2", "Bearer nope", "leak", "dropped"):
        assert secret not in wire, f"secret-ish value {secret!r} left the machine: {wire}"


def test_every_request_sends_bearer_and_keeps_the_key_out_of_the_query(stub) -> None:
    endpoint, recorded = stub
    _roundtrip(endpoint)

    assert len(recorded) == 5, f"expected 5 calls, recorded {len(recorded)}"
    for req in recorded:
        assert req["headers"].get("Authorization") == f"Bearer {LICENCE_KEY}", req
        assert req["headers"].get("Content-Type") == "application/json", req
        assert LICENCE_KEY not in req["path"], f"licence key leaked into the request target: {req['path']}"
    assert "since=0" in recorded[-1]["path"], f"fetch_events must pass since as query param: {recorded[-1]}"
