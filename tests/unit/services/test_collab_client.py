"""Unit tests for the stdlib-only collaboration client."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request

import pytest

from pentool.core.license import LicenseInfo
from pentool.services.collab import (
    DEFAULT_ENDPOINT,
    CollabClient,
    CollabError,
    collab_enabled,
    event_id_for,
    mask_payload_for_share,
)


def _pro_collab_license() -> LicenseInfo:
    """A PRO licence carrying the Collaborator feature (what a PRO key grants)."""
    return LicenseInfo(valid=True, plan="pro", features=["team_collab"])


def _free_license() -> LicenseInfo:
    return LicenseInfo(valid=False, plan="free", features=[])


@pytest.fixture
def pro_collab(monkeypatch):
    """Pin the session licence to PRO + team_collab for create/join tests."""
    monkeypatch.setattr("pentool.core.license.get_session_license", _pro_collab_license)


class _FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_mask_payload_for_share_strips_query_and_keeps_whitelist():
    payload = {
        "method": "GET",
        "host": "example.com",
        "path": "/api/login?token=abc&x=1",
        "status": 200,
        "size": 123,
        "duration_ms": 12,
        "source": "proxy",
        "cookie": "session=xyz",
        "authorization": "Bearer nope",
        "request_body": "password=hunter2",
        "unknown": "dropped",
    }
    masked = mask_payload_for_share("proxy_entry", payload)
    assert masked == {
        "method": "GET",
        "host": "example.com",
        "path": "/api/login",
        "status": 200,
        "size": 123,
        "duration_ms": 12,
        "source": "proxy",
    }
    assert "request_body" not in masked and "unknown" not in masked


def test_mask_payload_for_share_masks_secret_like_keys():
    masked = mask_payload_for_share("scanner_finding", {"title": "SQLi", "severity": "high"})
    assert masked == {"title": "SQLi", "severity": "high"}
    # Unknown event types yield an empty payload.
    assert mask_payload_for_share("unknown_type", {"path": "/x?y=1"}) == {}
    for etype in ("scope_add", "scope_remove"):
        assert mask_payload_for_share(etype, {"pattern": "*.example.com", "host": "example.com"}) == {
            "pattern": "*.example.com",
            "host": "example.com",
        }
    # Canonical presence vocabulary (server: join | leave | heartbeat).
    assert mask_payload_for_share("presence", {"state": "join", "extra": 1}) == {"state": "join"}


def test_event_id_for_is_stable_and_distinct():
    a = event_id_for("room1", "mark_done", "item-1")
    assert a == event_id_for("room1", "mark_done", "item-1")
    assert a != event_id_for("room1", "mark_done", "item-2")
    assert len(a) == 32
    int(a, 16)


def test_create_room_builds_request(monkeypatch, pro_collab):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        captured["timeout"] = timeout
        return _FakeResponse(json.dumps({"room_id": "r1"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = CollabClient("lic-123", machine_id="m-1")
    result = client.create_room("team")
    assert result == {"room_id": "r1"}
    req = captured["request"]
    assert req.get_method() == "POST"
    assert req.full_url == f"{DEFAULT_ENDPOINT}/api/collab/rooms"
    assert req.get_header("Authorization") == "Bearer lic-123"
    assert req.get_header("Content-type") == "application/json"
    assert req.get_header("Origin") == "https://collab.pentool.pro"
    assert json.loads(req.data) == {"name": "team", "machine_id": "m-1"}


def test_join_builds_request(monkeypatch, pro_collab):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        return _FakeResponse(json.dumps({"room_id": "r1", "member_id": "m1"}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = CollabClient("lic-123")
    assert client.join("invite-token") == {"room_id": "r1", "member_id": "m1"}
    req = captured["request"]
    assert req.get_method() == "POST"
    assert req.full_url == f"{DEFAULT_ENDPOINT}/api/collab/join"
    assert json.loads(req.data) == {"token": "invite-token"}


def test_collab_enabled_follows_the_pro_feature(monkeypatch):
    monkeypatch.setattr("pentool.core.license.get_session_license", _pro_collab_license)
    assert collab_enabled() is True
    monkeypatch.setattr("pentool.core.license.get_session_license", _free_license)
    assert collab_enabled() is False
    # A valid PRO licence that does not carry team_collab still gets nothing.
    monkeypatch.setattr(
        "pentool.core.license.get_session_license",
        lambda: LicenseInfo(valid=True, plan="pro", features=["scanner_pro"]),
    )
    assert collab_enabled() is False


def test_collab_enabled_fails_closed_when_licence_cannot_be_read(monkeypatch):
    def boom():
        raise RuntimeError("licence store exploded")

    monkeypatch.setattr("pentool.core.license.get_session_license", boom)
    assert collab_enabled() is False


@pytest.mark.parametrize("action", ["create_room", "join"])
def test_free_key_cannot_create_or_join_before_any_request(monkeypatch, action):
    calls = []

    def fake_urlopen(request, timeout=None):
        calls.append(request)
        return _FakeResponse(b"{}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr("pentool.core.license.get_session_license", _free_license)
    client = CollabClient("lic-free")
    with pytest.raises(CollabError) as excinfo:
        if action == "create_room":
            client.create_room("team")
        else:
            client.join("invite-token")
    err = excinfo.value
    assert err.status == 403
    assert err.code == "collab_not_enabled"
    assert calls == [], "an unlicensed create/join must not hit the network"


def test_post_event_masks_payload_and_uses_event_id(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=None):
        captured["request"] = request
        return _FakeResponse(b"")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = CollabClient("lic-123")
    client.post_event(
        "room-9",
        "proxy_entry",
        {"method": "GET", "path": "/p?sid=1", "cookie": "c", "junk": 1},
        event_id="fixed-id",
    )
    req = captured["request"]
    assert req.full_url == f"{DEFAULT_ENDPOINT}/api/collab/rooms/room-9/events"
    body = json.loads(req.data)
    assert body["event_id"] == "fixed-id"
    assert body["type"] == "proxy_entry"
    assert body["payload"] == {"method": "GET", "path": "/p"}
    assert "cookie" not in body["payload"] and "junk" not in body["payload"]


def test_http_error_raises_collab_error(monkeypatch, pro_collab):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            request.full_url,
            401,
            "Unauthorized",
            hdrs=None,
            fp=io.BytesIO(json.dumps({"code": "invalid_licence", "message": "bad key"}).encode()),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    client = CollabClient("bad")
    with pytest.raises(CollabError) as excinfo:
        client.create_room()
    err = excinfo.value
    assert err.status == 401
    assert err.code == "invalid_licence"
    assert "bad key" in str(err)
