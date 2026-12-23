"""Unit tests: services/proxy_service.py — storage boundaries, queue, filters, export.

HttpStorage is replaced by a recording in-memory double with switchable errors;
ProxyAPI is a MagicMock whose get_proxy() returns a fake proxy; EventBus is a
MagicMock — no real SQLite file, sockets or event loop are touched.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pentool.collections.filter_predicate import FilterOp, FilterPredicate, FilterSpec
from pentool.services import proxy_service as proxy_service_module
from pentool.services.proxy_service import ProxyService


class _FakeStorage:
    """Recording HttpStorage double with per-method error switches."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.init_error: Exception | None = None
        self.fail_times = 0
        self.add_error: Exception | None = None
        self.add_results: list[int] = [10]
        self.get_metadata_error: Exception | None = None
        self.count_error: Exception | None = None
        self.full_entry_error: Exception | None = None
        self.delete_error: Exception | None = None
        self.update_response_error: Exception | None = None
        self.update_request_error: Exception | None = None
        self.clear_error: Exception | None = None
        self.close_error: Exception | None = None
        self.export_error: Exception | None = None
        self.export_rows = [{"id": 1}]
        self.rows = [{"id": 1}]
        self.count_value = 3
        self.full_entry = {"id": 1, "request_body": "x"}
        self.switch_error: Exception | None = None

    async def init_db(self, path: str) -> None:
        self.calls.append(("init_db", path))
        if self.init_error is not None:
            raise self.init_error

    async def add_request(self, parsed: object, response: object, is_websocket: bool = False) -> int:
        self.calls.append(("add_request", parsed, response, is_websocket))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise RuntimeError("database is locked")
        if self.add_error is not None:
            raise self.add_error
        return self.add_results.pop(0) if self.add_results else 10

    async def get_metadata_batch(self, **kwargs: object) -> list[dict]:
        self.calls.append(("get_metadata_batch", kwargs))
        if self.get_metadata_error is not None:
            raise self.get_metadata_error
        return self.rows

    async def count(self, filters: FilterSpec | None) -> int:
        self.calls.append(("count", filters))
        if self.count_error is not None:
            raise self.count_error
        return self.count_value

    async def get_request_by_id(self, request_id: int) -> dict | None:
        self.calls.append(("get_request_by_id", request_id))
        return {"id": request_id}

    async def get_full_entry(self, row_id: int) -> dict | None:
        self.calls.append(("get_full_entry", row_id))
        if self.full_entry_error is not None:
            raise self.full_entry_error
        return self.full_entry

    async def delete(self, row_id: int) -> None:
        self.calls.append(("delete", row_id))
        if self.delete_error is not None:
            raise self.delete_error

    async def update_response(self, row_id: int, response: object) -> None:
        self.calls.append(("update_response", row_id, response))
        if self.update_response_error is not None:
            raise self.update_response_error

    async def update_request(self, row_id: int, req: object) -> None:
        self.calls.append(("update_request", row_id, req))
        if self.update_request_error is not None:
            raise self.update_request_error

    async def update_color(self, request_id: int, color: str) -> None:
        self.calls.append(("update_color", request_id, color))

    async def update_tags(self, request_id: int, tags: str) -> None:
        self.calls.append(("update_tags", request_id, tags))

    async def update_comment(self, request_id: int, comment: str) -> None:
        self.calls.append(("update_comment", request_id, comment))

    async def clear_all(self) -> None:
        self.calls.append(("clear_all",))
        if self.clear_error is not None:
            raise self.clear_error

    async def close(self) -> None:
        self.calls.append(("close",))
        if self.close_error is not None:
            raise self.close_error

    async def export_all_requests(self, limit: int = 10000) -> list[dict]:
        self.calls.append(("export_all_requests", limit))
        if self.export_error is not None:
            raise self.export_error
        return self.export_rows

    async def switch_db(self, path: str) -> None:
        self.calls.append(("switch_db", path))
        if self.switch_error is not None:
            raise self.switch_error


def _service(
    *,
    storage: _FakeStorage | None = None,
    proxy: object | None = None,
    on_storage_error: object | None = None,
) -> tuple[ProxyService, _FakeStorage]:
    fake_storage = storage if storage is not None else _FakeStorage()
    proxy_api = MagicMock()
    proxy_api.get_proxy = MagicMock(return_value=proxy)
    svc = ProxyService(
        proxy_api=proxy_api,
        db_path="proj.db",
        event_bus=MagicMock(),
        on_storage_error=on_storage_error,
        storage=fake_storage,
    )
    return svc, fake_storage


class TestStorageErrorReporting:
    @pytest.mark.asyncio
    async def test_init_failure_reports_context_message(self) -> None:
        reported: list[str] = []
        svc, storage = _service(on_storage_error=reported.append)
        storage.init_error = RuntimeError("database is locked")

        await svc.init_storage()

        assert svc.is_storage_ready() is False
        assert reported == ["Failed to open project database: database is locked"]

    @pytest.mark.asyncio
    async def test_callback_exception_is_swallowed_and_logged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(proxy_service_module, "logger", log)
        callback = MagicMock(side_effect=RuntimeError("ui gone"))
        svc, storage = _service(on_storage_error=callback)
        storage.init_error = ValueError("")  # empty message -> exception type name

        await svc.init_storage()

        callback.assert_called_once_with("Failed to open project database: ValueError")
        assert any("storage-error callback failed" in str(c) for c in log.debug.call_args_list)


class TestPreStorageQueue:
    @pytest.mark.asyncio
    async def test_queue_drops_oldest_when_full(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(proxy_service_module, "logger", log)
        svc, _storage = _service()
        svc._pre_storage_queue_max = 2
        first = SimpleNamespace(id="first")
        second = SimpleNamespace(id="second")
        third = SimpleNamespace(id="third")

        assert await svc.store_request(first) is None
        assert await svc.store_request(second) is None
        assert await svc.store_request(third) is None

        assert svc._pre_storage_queue == [second, third]
        assert any("pre_storage_queue full" in str(c) and c.args[1:] == (2, "first") for c in log.error.call_args_list)


class TestStoreRequest:
    @pytest.mark.asyncio
    async def test_retry_succeeds_and_returns_row_id(self) -> None:
        svc, storage = _service()
        storage.fail_times = 1
        storage.add_results = [9]
        req = SimpleNamespace(
            to_parsed_request=MagicMock(return_value="parsed"),
            response=None,
            is_websocket=True,
            id="req-1",
        )
        svc._storage_ready = True

        row_id = await svc.store_request(req)

        assert row_id == 9
        add_calls = [c for c in storage.calls if c[0] == "add_request"]
        assert len(add_calls) == 2
        assert add_calls[0] == ("add_request", "parsed", None, True)


class TestEffectiveFilters:
    def test_defaults_to_http_only(self) -> None:
        svc, _ = _service()
        spec = svc._effective_filters(None)
        assert len(spec.predicates) == 1
        predicate = spec.predicates[0]
        assert (predicate.field, predicate.operator, predicate.value) == ("is_websocket", FilterOp.EQ, False)

    def test_explicit_is_websocket_is_kept_once(self) -> None:
        svc, _ = _service()
        spec = svc._effective_filters(FilterSpec(predicates=[FilterPredicate("is_websocket", FilterOp.EQ, True)]))
        assert [(p.field, p.operator, p.value) for p in spec.predicates] == [("is_websocket", FilterOp.EQ, True)]

    def test_scope_only_expands_to_proxy_scope_hosts(self) -> None:
        proxy = SimpleNamespace(scope=["a.com", "b.com"])
        svc, _ = _service(proxy=proxy)
        spec = svc._effective_filters(FilterSpec(predicates=[FilterPredicate("scope_only", FilterOp.EQ, True)]))
        summary = [(p.field, p.operator, p.value) for p in spec.predicates]
        assert ("hosts", FilterOp.IN, ["a.com", "b.com"]) in summary
        assert ("is_websocket", FilterOp.EQ, False) in summary

    def test_scope_only_with_no_proxy_scope_adds_no_hosts(self) -> None:
        svc, _ = _service(proxy=None)
        spec = svc._effective_filters(FilterSpec(predicates=[FilterPredicate("scope_only", FilterOp.EQ, True)]))
        assert all(p.field != "hosts" for p in spec.predicates)

    def test_non_matching_scope_only_operator_is_kept_as_regular_predicate(self) -> None:
        svc, _ = _service()
        spec = svc._effective_filters(
            FilterSpec(
                predicates=[
                    FilterPredicate("scope_only", FilterOp.NEQ, True),
                    FilterPredicate("method", FilterOp.EQ, "POST"),
                ]
            )
        )
        summary = [(p.field, p.operator, p.value) for p in spec.predicates]
        assert ("scope_only", FilterOp.NEQ, True) in summary
        assert ("method", FilterOp.EQ, "POST") in summary
        assert ("is_websocket", FilterOp.EQ, False) in summary


class TestHistoryAccessors:
    @pytest.mark.asyncio
    async def test_count_history_not_ready_returns_zero(self) -> None:
        svc, storage = _service()
        assert await svc.count_history() == 0
        assert storage.calls == []

    @pytest.mark.asyncio
    async def test_count_history_exception_returns_zero(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        storage.count_error = RuntimeError("db gone")
        assert await svc.count_history() == 0
        assert storage.calls[0][0] == "count"

    @pytest.mark.asyncio
    async def test_get_full_entry_not_ready_and_error(self) -> None:
        svc, storage = _service()
        assert await svc.get_full_entry(5) is None
        assert storage.calls == []

        svc._storage_ready = True
        storage.full_entry_error = RuntimeError("row broken")
        assert await svc.get_full_entry(5) is None
        storage.full_entry_error = None
        assert await svc.get_full_entry(5) == {"id": 1, "request_body": "x"}

    @pytest.mark.asyncio
    async def test_delete_request_swallows_storage_error(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        storage.delete_error = RuntimeError("locked")

        await svc.delete_request(7)

        assert ("delete", 7) in storage.calls

    @pytest.mark.asyncio
    async def test_update_response_swallows_storage_error(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        storage.update_response_error = RuntimeError("locked")
        response = SimpleNamespace(status=200)

        await svc.update_response(4, response)

        assert ("update_response", 4, response) in storage.calls


class TestUpdateRequest:
    @pytest.mark.asyncio
    async def test_update_request_skipped_when_storage_not_ready(self) -> None:
        svc, storage = _service()
        await svc.update_request(1, "req")
        assert storage.calls == []

    @pytest.mark.asyncio
    async def test_update_request_persists_when_ready(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        updated = MagicMock()
        updated.status = "forwarded"

        await svc.update_request(3, updated)

        assert ("update_request", 3, updated) in storage.calls

    @pytest.mark.asyncio
    async def test_update_request_error_is_logged_not_raised(self, monkeypatch: pytest.MonkeyPatch) -> None:
        log = MagicMock()
        monkeypatch.setattr(proxy_service_module, "logger", log)
        svc, storage = _service()
        svc._storage_ready = True
        storage.update_request_error = RuntimeError("row gone")

        await svc.update_request(6, "req")

        assert any("update_request" in str(c) and c.args[1:] == (6,) for c in log.error.call_args_list)


class TestClearCloseExport:
    @pytest.mark.asyncio
    async def test_clear_history_swallows_error(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        storage.clear_error = RuntimeError("locked")

        await svc.clear_history()

        assert ("clear_all",) in storage.calls

    @pytest.mark.asyncio
    async def test_close_error_keeps_ready_flag(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True
        storage.close_error = RuntimeError("already closed")

        await svc.close()

        assert ("close",) in storage.calls
        assert svc.is_storage_ready() is True

    @pytest.mark.asyncio
    async def test_close_success_marks_storage_not_ready(self) -> None:
        svc, storage = _service()
        svc._storage_ready = True

        await svc.close()

        assert ("close",) in storage.calls
        assert svc.is_storage_ready() is False

    @pytest.mark.asyncio
    async def test_export_all_requests_paths(self) -> None:
        svc, storage = _service()
        assert await svc.export_all_requests() == []
        assert storage.calls == []

        svc._storage_ready = True
        assert await svc.export_all_requests(limit=25) == [{"id": 1}]
        assert ("export_all_requests", 25) in storage.calls

        storage.export_error = RuntimeError("export failed")
        assert await svc.export_all_requests(limit=25) == []

    @pytest.mark.asyncio
    async def test_reload_from_proxy_not_ready_does_nothing(self) -> None:
        proxy = SimpleNamespace(get_requests=MagicMock(return_value=[]), scope=[])
        svc, storage = _service(proxy=proxy)

        await svc.reload_from_proxy(svc._proxy_api)

        assert storage.calls == []

    @pytest.mark.asyncio
    async def test_reload_from_proxy_clears_and_replays_requests(self) -> None:
        req = SimpleNamespace(
            to_parsed_request=MagicMock(return_value="parsed-1"),
            response="resp-1",
            is_websocket=True,
        )
        proxy = SimpleNamespace(get_requests=MagicMock(return_value=[req]), scope=[])
        svc, storage = _service(proxy=proxy)
        svc._storage_ready = True

        await svc.reload_from_proxy(svc._proxy_api)

        assert storage.calls[0] == ("clear_all",)
        assert ("add_request", "parsed-1", "resp-1", True) in storage.calls
        proxy.get_requests.assert_called_once_with(limit=100_000)

    @pytest.mark.asyncio
    async def test_reload_from_proxy_without_proxy_only_clears(self) -> None:
        svc, storage = _service(proxy=None)
        svc._storage_ready = True

        await svc.reload_from_proxy(MagicMock())

        assert storage.calls == [("clear_all",)]

    @pytest.mark.asyncio
    async def test_reload_from_proxy_defaults_websocket_flag(self) -> None:
        req = SimpleNamespace(to_parsed_request=MagicMock(return_value="parsed-2"), response=None)
        proxy = SimpleNamespace(get_requests=MagicMock(return_value=[req]), scope=[])
        svc, storage = _service(proxy=proxy)
        svc._storage_ready = True

        await svc.reload_from_proxy(svc._proxy_api)

        assert ("add_request", "parsed-2", None, False) in storage.calls
