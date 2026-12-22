"""Regression test for the ScannerTabRepository.save_tab UNIQUE race (QA-P0-D1).

Live QA P0-07: pressing Start in Scanner crashed with
`IntegrityError: UNIQUE constraint failed: scanner_tabs.tab_uid` at
`pro/pentool/api/scanner_tab_repository.py` in the INSERT branch of
save_tab. `_auto_save_tab` uses `run_worker(..., exclusive=False)`, so two
concurrent save_tab calls for the same tab_uid both passed the SELECT check
and both tried to INSERT. Fixed by a single atomic upsert
(`INSERT ... ON CONFLICT(tab_uid) DO UPDATE`).
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
from pathlib import Path

import pytest

# Skip all tests if the PRO tree (scanner_tab_repository) is not importable.
pytest.importorskip("pentool.api.scanner_tab_repository")

from pentool.api.scanner_tab_repository import ScannerTabRepository

_TMP_DIR = Path(__file__).resolve().parent / "_tmp_upsert"

_TABLE_SQL = """
CREATE TABLE scanner_tabs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tab_uid     TEXT    NOT NULL DEFAULT '',
    tab_name    TEXT    NOT NULL DEFAULT 'Scan',
    target_url  TEXT    NOT NULL DEFAULT '',
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX idx_scanner_tabs_uid ON scanner_tabs (tab_uid);
"""


def _make_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(_TABLE_SQL)
        conn.commit()
    finally:
        conn.close()


def _row_count(db_path: Path, tab_uid: str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute("SELECT COUNT(*) FROM scanner_tabs WHERE tab_uid = ?", (tab_uid,))
        return int(cur.fetchone()[0])
    finally:
        conn.close()


def _fresh_db(name: str) -> Path:
    _TMP_DIR.mkdir(parents=True, exist_ok=True)
    db_path = _TMP_DIR / name
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(str(db_path) + suffix)
        if candidate.exists():
            candidate.unlink()
    _make_db(db_path)
    return db_path


def test_save_tab_sequential_upsert_keeps_one_row():
    """(a) Saving the same tab_uid twice updates in place, row count stays 1."""
    db_path = _fresh_db("seq.db")

    async def scenario():
        repo = ScannerTabRepository(db_path=str(db_path))
        try:
            await repo.save_tab("uid-1", "Scan 1", "https://a/")
            await repo.save_tab("uid-1", "Scan 1", "https://b/")
            assert _row_count(db_path, "uid-1") == 1
            tabs = await repo.get_tabs()
            assert len(tabs) == 1
            assert tabs[0]["tab_uid"] == "uid-1"
            assert tabs[0]["target_url"] == "https://b/"
        finally:
            await repo.close()

    try:
        asyncio.run(scenario())
    finally:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


def test_save_tab_concurrent_same_uid_no_integrity_error():
    """(b) Two concurrent save_tab calls for the same tab_uid must not raise
    IntegrityError; (c) get_tabs lists both tabs; (d) delete_tab removes one."""
    db_path = _fresh_db("race.db")

    async def scenario():
        repo = ScannerTabRepository(db_path=str(db_path))
        try:
            # Open the connection before the race so both workers share it.
            assert await repo.ensure_open()
            await asyncio.gather(
                repo.save_tab("uid-2", "Scan 2", "https://race-a/"),
                repo.save_tab("uid-2", "Scan 2", "https://race-b/"),
            )
            assert _row_count(db_path, "uid-2") == 1

            await repo.save_tab("uid-1", "Scan 1", "https://a/")
            tabs = await repo.get_tabs()
            assert {t["tab_uid"] for t in tabs} == {"uid-1", "uid-2"}

            await repo.delete_tab("uid-1")
            tabs_after = await repo.get_tabs()
            assert [t["tab_uid"] for t in tabs_after] == ["uid-2"]
        finally:
            await repo.close()

    try:
        asyncio.run(scenario())
    finally:
        shutil.rmtree(_TMP_DIR, ignore_errors=True)
