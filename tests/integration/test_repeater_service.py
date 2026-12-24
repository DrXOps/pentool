"""Integration tests: RepeaterService — HTTP sending with a version-agnostic session fake."""

from __future__ import annotations

from typing import Any

import pytest

from pentool.services.repeater_service import RepeaterService
from pentool.utils.http_client import HTTPClient
from pentool.utils.parser import ParsedResponse


class _FakeResponse:
    def __init__(self, status: int, body: bytes, reason: str = "OK", headers: dict[str, str] | None = None) -> None:
        self.status = status
        self._body = body
        self.reason = reason
        self.headers = headers or {"Content-Type": "text/plain"}
        self.charset = "utf-8"

    async def read(self) -> bytes:
        return self._body

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: object) -> bool:
        return False


class _FakeSession:
    """Minimal aiohttp.ClientSession.request boundary; no ClientResponse internals."""

    def __init__(self, response: _FakeResponse) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, "kwargs": kwargs})
        return self.response


@pytest.fixture
def stub_http(monkeypatch: pytest.MonkeyPatch):
    """Install a fake HTTPClient session; return (session, response) after setup."""

    def install(status: int = 200, body: bytes = b"OK") -> tuple[_FakeSession, _FakeResponse]:
        response = _FakeResponse(status, body)
        session = _FakeSession(response)

        async def fake_get_session(self: HTTPClient) -> _FakeSession:
            return session

        monkeypatch.setattr(HTTPClient, "_get_session", fake_get_session)
        return session, response

    return install


@pytest.fixture
def service():
    return RepeaterService()


@pytest.mark.integration
class TestRepeaterService:
    async def test_send_request_success(self, service: RepeaterService, stub_http) -> None:
        """Mock GET -> status=200; send_request -> (ParsedResponse, elapsed_ms >= 0, None)."""
        session, _ = stub_http(status=200, body=b"OK")
        raw = "GET http://example.com/api HTTP/1.1\r\nHost: example.com\r\n\r\n"
        resp, elapsed, err = await service.send_request(raw)

        assert isinstance(resp, ParsedResponse)
        assert resp.status == 200
        assert resp.body == "OK"
        assert elapsed >= 0
        assert err is None
        assert len(session.calls) == 1
        assert session.calls[0]["method"] == "GET"
        assert session.calls[0]["url"] == "http://example.com/api"

        await service.close()

    async def test_send_request_invalid_raw(self, service: RepeaterService) -> None:
        """send_request("not a request") -> (None, 0, str) - parse error."""
        resp, elapsed, err = await service.send_request("not a request")
        assert resp is None
        assert elapsed == 0
        assert isinstance(err, str)

        await service.close()

    async def test_send_request_post(self, service: RepeaterService, stub_http) -> None:
        """Mock POST -> status=201; send a POST request -> resp.status == 201."""
        session, _ = stub_http(status=201, body=b"Created")
        raw = (
            "POST http://example.com/api HTTP/1.1\r\n"
            "Host: example.com\r\n"
            "Content-Type: application/json\r\n"
            "\r\n"
            '{"key": "value"}'
        )
        resp, elapsed, err = await service.send_request(raw)

        assert resp is not None
        assert resp.status == 201
        assert resp.body == "Created"
        assert err is None
        assert session.calls[0]["method"] == "POST"
        assert session.calls[0]["kwargs"]["data"] == b'{"key": "value"}'

        await service.close()

    async def test_elapsed_ms_non_negative(self, service: RepeaterService, stub_http) -> None:
        """elapsed_ms is always >= 0."""
        stub_http(status=200, body=b"ok")
        raw = "GET http://example.com/timing HTTP/1.1\r\nHost: example.com\r\n\r\n"
        _, elapsed, _ = await service.send_request(raw)

        assert elapsed >= 0

        await service.close()

    async def test_close_no_error(self, service: RepeaterService, stub_http) -> None:
        """service.close() is a no-op: no exception, API layer state stays intact."""
        stub_http(status=200, body=b"bye")
        raw = "GET http://example.com/close HTTP/1.1\r\nHost: example.com\r\n\r\n"
        await service.send_request(raw)

        api = service._repeater_api
        assert api is not None

        # close() is a deliberate no-op (the API layer owns the HTTP client):
        # it returns None and leaves the attached RepeaterAPI untouched.
        assert await service.close() is None
        assert service._repeater_api is api
        assert await service.close() is None
