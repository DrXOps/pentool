"""`--smart` writes an intent row into history immediately (release queue item 6).

Starting with a target launches the browser for about a second; during that window the history is
empty and reads as "nothing works". The contract now: one placeholder row per URL, and no status
message in the *comment* column (a comment is user data; writing "fetch started"/"captured" there
lit the 💬 marker on requests the user never commented on). The placeholders are removed once the
fetch is over — the real captured requests replace them.
"""

from __future__ import annotations

import pytest

from pentool.tui.app import PentoolApp


class _Service:
    def __init__(self) -> None:
        self.stored: list = []
        self.comments: dict[int, str] = {}
        self.deleted: list[int] = []
        self._next = 1

    async def store_request(self, entry):
        self.stored.append(entry)
        row_id = self._next
        self._next += 1
        return row_id

    async def update_comment(self, row_id: int, comment: str) -> None:
        self.comments[row_id] = comment

    async def delete_request(self, row_id: int) -> None:
        self.deleted.append(row_id)


def _app(service) -> PentoolApp:
    app = PentoolApp()
    app._skip_project_guard = True
    app._proxy_service = service
    return app


@pytest.mark.asyncio
async def test_pending_rows_are_stored_and_marked() -> None:
    service = _Service()
    app = _app(service)

    rows = await app._store_pending_history_rows(["example.com", "https://other.test/x"])

    assert len(rows) == 2, "one intent row per URL"
    assert [entry.url for entry in service.stored] == ["https://example.com", "https://other.test/x"]
    assert service.comments == {}, "плейсхолдер не должен писать статус в комментарий (это данные пользователя)"


@pytest.mark.asyncio
async def test_pending_rows_are_removed_after_the_fetch() -> None:
    service = _Service()
    app = _app(service)
    rows = await app._store_pending_history_rows(["example.com"])

    await app._finalize_pending_history_rows(rows)

    assert service.deleted == rows, "плейсхолдеры убираются: реальные запросы приходят своими строками"
    assert service.comments == {}, "комментарий остаётся пользовательскими данными"


@pytest.mark.asyncio
async def test_without_a_service_nothing_raises() -> None:
    app = PentoolApp()
    app._skip_project_guard = True
    app._proxy_service = None

    assert await app._store_pending_history_rows(["example.com"]) == []
    await app._finalize_pending_history_rows([])
