"""Tests for pentool.mcp.audit (append-only JSONL audit log)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from pentool.mcp import audit as audit_mod

_ENV = "PENTOOL_MCP_AUDIT_PATH"
_MAX_BYTES = 5 * 1024 * 1024
_TMP_DIR = Path(__file__).parent / "_tmp"


def _cleanup_audit_files() -> None:
    if not _TMP_DIR.exists():
        return
    for candidate in list(_TMP_DIR.iterdir()):
        try:
            if candidate.is_file():
                candidate.unlink()
        except OSError:
            pass


@pytest.fixture
def audit_dir():
    """Scratch dir next to the tests (tmp_path is unavailable in this sandbox)."""
    try:
        _TMP_DIR.mkdir(exist_ok=True)
        probe = _TMP_DIR / ".probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except Exception:
        raise
    _cleanup_audit_files()
    yield _TMP_DIR
    _cleanup_audit_files()


@pytest.fixture
def audit_file(audit_dir):
    return audit_dir / "mcp_audit.jsonl"


def test_audit_path_env_override_and_default(monkeypatch, audit_file):
    monkeypatch.setenv(_ENV, str(audit_file))
    assert audit_mod.audit_path() == audit_file

    monkeypatch.delenv(_ENV, raising=False)
    expected = Path.home() / ".config" / "pentool" / "logs" / "mcp_audit.jsonl"
    assert audit_mod.audit_path() == expected

    monkeypatch.setenv(_ENV, "")
    assert audit_mod.audit_path() == expected


def test_write_audit_appends_single_record_with_all_fields(monkeypatch, audit_file):
    monkeypatch.setenv(_ENV, str(audit_file))

    audit_mod.write_audit(
        "proxy.send",
        {"url": "http://example.test", "n": 1},
        duration_ms=42,
        ok=True,
        error=None,
        job_id="job-1",
        unsafe_any_host=True,
        read_only=False,
    )

    assert audit_file.exists()
    lines = audit_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])

    for key in (
        "ts",
        "tool",
        "args",
        "duration_ms",
        "ok",
        "error",
        "job_id",
        "unsafe_any_host",
        "read_only",
    ):
        assert key in record, f"missing field: {key}"

    assert record["ts"].endswith("Z")
    assert record["tool"] == "proxy.send"
    assert record["args"] == {"url": "http://example.test", "n": 1}
    assert record["duration_ms"] == 42
    assert record["ok"] is True
    assert record["error"] is None
    assert record["job_id"] == "job-1"
    assert record["unsafe_any_host"] is True
    assert record["read_only"] is False


def test_write_audit_appends_second_line(monkeypatch, audit_file):
    monkeypatch.setenv(_ENV, str(audit_file))
    audit_mod.write_audit("a", {}, 1, True)
    audit_mod.write_audit("b", {}, 2, False, error="boom", job_id="j2", read_only=True)

    lines = audit_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    second = json.loads(lines[1])
    assert second["tool"] == "b"
    assert second["ok"] is False
    assert second["error"] == "boom"
    assert second["job_id"] == "j2"
    assert second["read_only"] is True


def test_long_arg_string_is_truncated(monkeypatch, audit_file):
    monkeypatch.setenv(_ENV, str(audit_file))
    long_str = "a" * 1000

    audit_mod.write_audit(
        "http.request",
        {
            "body": long_str,
            "nested": {"headers": {"x-long": long_str}, "list": [long_str, "short"]},
            "count": 5,
        },
        duration_ms=10,
        ok=True,
    )

    record = json.loads(audit_file.read_text(encoding="utf-8").splitlines()[0])
    args = record["args"]

    assert len(args["body"]) == 301
    assert args["body"].endswith("\u2026")
    assert args["body"][:300] == "a" * 300
    assert len(args["nested"]["headers"]["x-long"]) == 301
    assert len(args["nested"]["list"][0]) == 301
    assert args["nested"]["list"][1] == "short"
    assert args["count"] == 5


def test_shrink_handles_non_string_types_and_depth():
    assert audit_mod._shrink(None) is None
    assert audit_mod._shrink(12) == 12
    assert audit_mod._shrink(True) is True
    assert audit_mod._shrink("short") == "short"
    assert audit_mod._shrink(("tuple",)) == ("tuple",)

    deep: object = "leaf" * 200
    for _ in range(10):
        deep = {"inner": deep}
    node = audit_mod._shrink(deep)
    for _ in range(10):
        assert isinstance(node, dict)
        node = node["inner"]
    assert node == "leaf" * 200


def test_rotate_if_needed_rotates_oversized_log(audit_dir):
    path = audit_dir / "mcp_audit.jsonl"
    path.write_bytes(b"x" * (_MAX_BYTES + 1))

    audit_mod.rotate_if_needed(path)

    rotated = path.with_name(path.name + ".1")
    assert rotated.exists()
    assert rotated.stat().st_size == _MAX_BYTES + 1
    assert not path.exists()


def test_rotate_if_needed_keeps_newest_three(audit_dir):
    path = audit_dir / "mcp_audit.jsonl"
    path.write_bytes(b"new" * 10)
    older = path.with_name(path.name + ".1")
    oldest = path.with_name(path.name + ".2")
    older.write_bytes(b"older")
    oldest.write_bytes(b"oldest")

    # Below threshold: nothing rotates.
    audit_mod.rotate_if_needed(path)
    assert path.exists()
    assert older.exists()
    assert oldest.exists()

    # Above threshold: .2 -> .3, .1 -> .2, path -> .1.
    path.write_bytes(b"x" * (_MAX_BYTES + 1))
    audit_mod.rotate_if_needed(path)

    assert not path.exists()
    assert path.with_name(path.name + ".1").stat().st_size == _MAX_BYTES + 1
    assert path.with_name(path.name + ".2").read_bytes() == b"older"
    assert path.with_name(path.name + ".3").read_bytes() == b"oldest"


def test_write_audit_rotates_before_append(monkeypatch, audit_dir):
    path = audit_dir / "mcp_audit.jsonl"
    path.write_bytes(b"x" * (_MAX_BYTES + 1))
    monkeypatch.setenv(_ENV, str(path))

    audit_mod.write_audit("tool", {"k": "v"}, 5, True)

    assert path.with_name(path.name + ".1").exists()
    assert path.exists()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1


def test_write_audit_never_raises_on_unwritable_path(monkeypatch, audit_dir, capsys):
    blocker = audit_dir / "not_a_dir"
    blocker.write_text("file", encoding="utf-8")
    monkeypatch.setenv(_ENV, str(blocker / "mcp_audit.jsonl"))

    audit_mod.write_audit("tool", {"k": "v"}, 5, True)

    err = capsys.readouterr().err
    assert err.strip() != ""
    assert len(err.strip().splitlines()) == 1
