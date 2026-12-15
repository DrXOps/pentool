"""The license API host and the readable "server unreachable" reason.

The activation and trial buttons used to talk to the shared workers.dev host,
which is blocked on some networks: the call timed out and the notification read
"License server unreachable: " with an empty message. These tests pin the
canonical host (the `license.pentool.pro/api/*` Worker route) and the error
text the user sees.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pentool.core import license as lic_mod
from pentool.core.license import _describe_network_error, activate_license, start_trial


def test_api_base_is_the_custom_domain() -> None:
    assert lic_mod._LICENSE_API_BASE == "https://license.pentool.pro"
    assert "workers.dev" not in lic_mod._LICENSE_API_BASE


def test_network_error_names_the_exception_type_when_the_message_is_empty() -> None:
    """aiohttp's TimeoutError carries no text — the old message ended in ': '."""
    text = _describe_network_error(TimeoutError())
    assert "TimeoutError" in text
    assert "license.pentool.pro" in text
    assert not text.endswith(": ")


def test_network_error_keeps_the_original_message() -> None:
    text = _describe_network_error(OSError("network is unreachable"))
    assert "OSError" in text
    assert "network is unreachable" in text


@pytest.mark.asyncio
async def test_activation_failure_explains_why_without_a_message(tmp_path) -> None:  # noqa: ANN001
    class _FailingSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):  # noqa: ANN002, ANN003
            return False

        def post(self, *a, **k):  # noqa: ANN002, ANN003
            raise TimeoutError()

    fake = MagicMock()
    fake.ClientSession = MagicMock(return_value=_FailingSession())
    fake.ClientTimeout = MagicMock(return_value=MagicMock())

    with (
        patch.dict("sys.modules", {"aiohttp": fake}),
        patch("pentool.core.license._LICENSE_FILE", tmp_path / "l.dat"),
    ):
        info = await activate_license("PTOOL-AAAA-BBBB-CCCC")

    assert info.valid is False
    assert "TimeoutError" in info.error
    assert "license.pentool.pro" in info.error


@pytest.mark.asyncio
async def test_trial_request_goes_to_the_custom_domain(monkeypatch) -> None:  # noqa: ANN001
    monkeypatch.setattr("pentool.core.license.get_machine_id", lambda: "machine-x")
    seen: list[str] = []

    class _Resp:
        status = 400

        async def json(self):
            return {"message": "nope"}

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):  # noqa: ANN002, ANN003
            return False

        def post(self, url, *a, **k):  # noqa: ANN002, ANN003
            seen.append(url)

            class _Ctx:
                async def __aenter__(self_inner):
                    return _Resp()

                async def __aexit__(self_inner, *args):  # noqa: ANN002, ANN003
                    return False

            return _Ctx()

    fake = MagicMock()
    fake.ClientSession = MagicMock(return_value=_Session())
    fake.ClientTimeout = MagicMock(return_value=MagicMock())

    with patch.dict("sys.modules", {"aiohttp": fake}):
        info = await start_trial()

    assert info.valid is False
    assert seen == ["https://license.pentool.pro/api/trial/start"]
