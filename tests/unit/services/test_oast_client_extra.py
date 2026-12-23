"""Unit tests: services/oast/client.py — OAST collaborator client (HTTP mocked)."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from unittest.mock import MagicMock

import pytest

from pentool.services.oast import client as oast_client_module
from pentool.services.oast.client import DEFAULT_ENDPOINT, OastClient, OastError


class _FakeUrlopenResponse:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeUrlopenResponse":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


def _patch_urlopen(monkeypatch: pytest.MonkeyPatch, raw: bytes = b'{"ok": true}') -> list[tuple[object, float | None]]:
    calls: list[tuple[object, float | None]] = []

    def fake_urlopen(request: object, timeout: float | None = None) -> _FakeUrlopenResponse:
        calls.append((request, timeout))
        return _FakeUrlopenResponse(raw)

    monkeypatch.setattr(urllib.request, "urlopen", MagicMock(side_effect=fake_urlopen))
    return calls


class TestOastError:
    def test_default_message_includes_status_and_code(self) -> None:
        exc = OastError(403, "forbidden")
        assert exc.status == 403
        assert exc.code == "forbidden"
        assert str(exc) == "HTTP 403: forbidden"

    def test_custom_message_wins(self) -> None:
        exc = OastError(400, "bad", "invalid licence")
        assert str(exc) == "invalid licence"


class TestClientInit:
    def test_defaults(self) -> None:
        client = OastClient("PTOOL-TEST-KEY")
        assert client.endpoint == DEFAULT_ENDPOINT
        assert client.timeout == 5.0
        assert client.machine_id == ""

    def test_endpoint_and_key_are_stored_without_trailing_slash(self) -> None:
        client = OastClient("key-1", endpoint="https://api.example/", timeout=2.5, machine_id="mid-1")
        assert client.endpoint == "https://api.example"
        assert client.licence_key == "key-1"
        assert client.timeout == 2.5
        assert client.machine_id == "mid-1"


class TestMachineId:
    def test_explicit_machine_id_is_returned(self) -> None:
        assert OastClient("k", machine_id="fixed-id")._machine_id() == "fixed-id"

    def test_falls_back_to_license_machine_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import pentool.core.license as license_module

        monkeypatch.setattr(license_module, "get_machine_id", lambda: "licence-mid")
        assert OastClient("k")._machine_id() == "licence-mid"

    def test_license_error_returns_empty_and_logs(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import pentool.core.license as license_module

        log = MagicMock()
        monkeypatch.setattr(oast_client_module, "logger", log)
        monkeypatch.setattr(license_module, "get_machine_id", MagicMock(side_effect=RuntimeError("boom")))
        assert OastClient("k")._machine_id() == ""
        assert log.debug.called


class TestRequest:
    def test_get_query_params_headers_and_timeout(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _patch_urlopen(monkeypatch, b'{"items": []}')
        client = OastClient("secret-key", endpoint="https://api.example", timeout=3.0)

        result = client._request("GET", "/api/x", params={"since": 5, "skip": None})

        assert result == {"items": []}
        request, timeout = calls[0]
        assert request.full_url == "https://api.example/api/x?since=5"
        assert request.get_method() == "GET"
        assert request.data is None
        assert request.get_header("Authorization") == "Bearer secret-key"
        assert request.get_header("Accept") == "application/json"
        assert timeout == 3.0

    def test_params_all_none_add_no_query_string(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _patch_urlopen(monkeypatch)
        OastClient("k", endpoint="https://api.example")._request("GET", "/p", params={"since": None})
        request, _timeout = calls[0]
        assert request.full_url == "https://api.example/p"

    def test_post_serialises_json_body(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _patch_urlopen(monkeypatch)
        OastClient("k", endpoint="https://api.example")._request("POST", "/p", body={"machine_id": "m1"})
        request, _timeout = calls[0]
        assert request.get_method() == "POST"
        assert json.loads(request.data.decode("utf-8")) == {"machine_id": "m1"}
        assert request.get_header("Content-type") == "application/json"

    def test_empty_response_body_returns_empty_dict(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_urlopen(monkeypatch, b"")
        assert OastClient("k", endpoint="https://api.example")._request("GET", "/p") == {}

    @pytest.mark.parametrize(
        ("raw", "expected_code", "expected_str"),
        [
            (b'{"code": "forbidden", "message": "no access"}', "forbidden", "no access"),
            (b'{"error": {"code": "nested_code"}}', "nested_code", "HTTP 403: nested_code"),
            (b'{"error": "plain_error", "code": ""}', "plain_error", "HTTP 403: plain_error"),
            (b"not-json", "http_error", "HTTP 403: http_error"),
            (b"[1, 2]", "http_error", "HTTP 403: http_error"),
        ],
    )
    def test_http_error_parses_code_and_message(
        self,
        monkeypatch: pytest.MonkeyPatch,
        raw: bytes,
        expected_code: str,
        expected_str: str,
    ) -> None:
        def fake_urlopen(request: object, timeout: float | None = None) -> object:
            raise urllib.error.HTTPError("https://api.example/p", 403, "Forbidden", None, io.BytesIO(raw))

        monkeypatch.setattr(urllib.request, "urlopen", MagicMock(side_effect=fake_urlopen))

        with pytest.raises(OastError) as exc_info:
            OastClient("k", endpoint="https://api.example")._request("GET", "/p")

        assert exc_info.value.status == 403
        assert exc_info.value.code == expected_code
        assert str(exc_info.value) == expected_str

    def test_http_error_with_undecodable_body_keeps_transport_status(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_urlopen(request: object, timeout: float | None = None) -> object:
            raise urllib.error.HTTPError("https://api.example/p", 500, "Server Error", None, io.BytesIO(b"\xff\xfe"))

        monkeypatch.setattr(urllib.request, "urlopen", MagicMock(side_effect=fake_urlopen))

        with pytest.raises(OastError) as exc_info:
            OastClient("k", endpoint="https://api.example")._request("GET", "/p")
        assert exc_info.value.status == 500
        assert exc_info.value.code == "http_error"


class TestPublicMethods:
    def test_fetch_token_posts_machine_id_and_normalises_fields(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _patch_urlopen(monkeypatch, b'{"token": "tok-1", "url": "https://c2.example/cap"}')
        client = OastClient("k", endpoint="https://api.example", machine_id="mid-9")

        result = client.fetch_token()

        request, _timeout = calls[0]
        assert request.get_method() == "POST"
        assert request.full_url == "https://api.example/api/collab/oast/token"
        assert json.loads(request.data.decode("utf-8")) == {"machine_id": "mid-9"}
        assert result == {"token": "tok-1", "url": "https://c2.example/cap"}

    def test_fetch_token_missing_fields_become_empty_strings(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_urlopen(monkeypatch, b"{}")
        assert OastClient("k", endpoint="https://api.example", machine_id="m").fetch_token() == {
            "token": "",
            "url": "",
        }

    def test_fetch_interactions_passes_since_and_returns_payload(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls = _patch_urlopen(monkeypatch, b'{"items": [{"id": 3}], "last_id": 3}')
        client = OastClient("k", endpoint="https://api.example")

        result = client.fetch_interactions(since=7)

        request, _timeout = calls[0]
        assert request.full_url == "https://api.example/api/collab/oast/interactions?since=7"
        assert result == {"items": [{"id": 3}], "last_id": 3}

    def test_fetch_interactions_normalises_bad_items_and_last_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_urlopen(monkeypatch, b'{"items": "nope", "last_id": "not-an-int"}')
        result = OastClient("k", endpoint="https://api.example").fetch_interactions(since=4)
        assert result == {"items": [], "last_id": 4}

    def test_fetch_interactions_defaults_when_keys_absent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _patch_urlopen(monkeypatch, b"{}")
        assert OastClient("k", endpoint="https://api.example").fetch_interactions(since=0) == {
            "items": [],
            "last_id": 0,
        }
