"""Custom request header (project_scope) wiring: storage, migration, client injection."""

from __future__ import annotations

import pytest

from pentool.core.config import Config
from pentool.core.db_schema import init_db
from pentool.services import custom_header
from pentool.utils import custom_headers as active
from pentool.utils.http_client import HTTPClient
from pentool.utils.parser import ParsedRequest


@pytest.fixture(autouse=True)
def _clean_active_headers():
    active.set_headers({})
    yield
    active.set_headers({})


async def _new_project(tmp_path, name: str) -> str:
    path = str(tmp_path / f"{name}.db")
    await init_db(path)
    return path


def test_validate_rejects_bad_name_and_newlines() -> None:
    assert custom_header.validate("", "v")
    assert custom_header.validate("Bad:Name", "v")
    assert custom_header.validate("X-Test", "line1\nline2")
    assert custom_header.validate("X-Test", "ok") is None


@pytest.mark.asyncio
async def test_header_is_stored_per_project_and_switches_with_the_project(tmp_path) -> None:
    project_a = await _new_project(tmp_path, "a")
    project_b = await _new_project(tmp_path, "b")

    await custom_header.save(project_a, custom_header.CustomHeader(True, "X-A", "one"))
    assert active.get_headers() == {"X-A": "one"}

    await custom_header.save(project_b, custom_header.CustomHeader(True, "X-B", "two"))
    assert active.get_headers() == {"X-B": "two"}

    await custom_header.load_and_apply(project_a)
    assert active.get_headers() == {"X-A": "one"}, "returning to project A must restore A's header"

    await custom_header.load_and_apply(project_b)
    assert active.get_headers() == {"X-B": "two"}


@pytest.mark.asyncio
async def test_disabled_header_clears_the_active_one(tmp_path) -> None:
    project = await _new_project(tmp_path, "p")
    await custom_header.save(project, custom_header.CustomHeader(True, "X-T", "1"))
    await custom_header.save(project, custom_header.CustomHeader(False, "X-T", "1"))
    assert active.get_headers() == {}


@pytest.mark.asyncio
async def test_legacy_global_marker_is_copied_into_a_new_project_once(tmp_path) -> None:
    project = await _new_project(tmp_path, "legacy")
    cfg = Config(scan_marker_enabled=True, scan_marker_name="X-Legacy", scan_marker_value="old")

    loaded = await custom_header.load_and_apply(project, config=cfg)
    assert loaded.as_headers() == {"X-Legacy": "old"}
    assert active.get_headers() == {"X-Legacy": "old"}

    # The project now owns the setting: a later config change must not override it.
    cfg.scan_marker_enabled = False
    loaded_again = await custom_header.load_and_apply(project, config=cfg)
    assert loaded_again.as_headers() == {"X-Legacy": "old"}

    # Changing it in the project replaces the value; the legacy config is untouched.
    await custom_header.save(project, custom_header.CustomHeader(True, "X-New", "new"))
    assert (await custom_header.load_and_apply(project, config=cfg)).as_headers() == {"X-New": "new"}


@pytest.mark.asyncio
async def test_empty_project_without_legacy_header_has_no_header(tmp_path) -> None:
    project = await _new_project(tmp_path, "empty")
    loaded = await custom_header.load_and_apply(project, config=Config())
    assert loaded.as_headers() == {}
    assert active.get_headers() == {}


@pytest.mark.asyncio
async def test_save_requires_a_valid_name_when_enabled(tmp_path) -> None:
    project = await _new_project(tmp_path, "bad")
    with pytest.raises(ValueError):
        await custom_header.save(project, custom_header.CustomHeader(True, "", "v"))


@pytest.mark.asyncio
async def test_http_client_merges_custom_header_even_with_extra_headers() -> None:
    """A client with auth extra_headers must still send the active project header.

    This is the regression: constructor-side injection was disabled whenever
    `extra_headers` was supplied, so a request carrying Cookie/Authorization
    silently lost the custom header.
    """
    from unittest.mock import AsyncMock, MagicMock

    resp = MagicMock()
    resp.status = 200
    resp.reason = "OK"
    resp.charset = "utf-8"
    resp.headers = {"content-type": "text/html"}
    resp.read = AsyncMock(return_value=b"ok")
    session = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session.request = MagicMock(return_value=cm)
    session.closed = False
    session.close = AsyncMock()

    active.set_headers({"X-Project": "yes"})
    client = HTTPClient(extra_headers={"Cookie": "sid=1"})
    client._session = session
    await client.send(ParsedRequest(method="GET", url="http://example.com/", headers={"Accept": "*/*"}))
    sent = session.request.call_args.kwargs["headers"]
    assert sent["Cookie"] == "sid=1"
    assert sent["X-Project"] == "yes"


@pytest.mark.asyncio
async def test_http_client_request_header_with_same_name_is_overridden() -> None:
    from unittest.mock import AsyncMock, MagicMock

    resp = MagicMock()
    resp.status = 200
    resp.reason = "OK"
    resp.charset = "utf-8"
    resp.headers = {}
    resp.read = AsyncMock(return_value=b"")
    session = MagicMock()
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    session.request = MagicMock(return_value=cm)
    session.closed = False
    session.close = AsyncMock()

    active.set_headers({"X-Project": "configured"})
    client = HTTPClient()
    client._session = session
    await client.send(ParsedRequest(method="GET", url="http://example.com/", headers={"X-Project": "from-request"}))
    assert session.request.call_args.kwargs["headers"]["X-Project"] == "configured"


def test_lightpanda_args_include_active_headers() -> None:
    active.set_headers({"X-Project": "v"})
    args = active.lightpanda_args()
    assert args == ["--http-header", "X-Project: v"]
