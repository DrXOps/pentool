"""SQLite database access via aiosqlite."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from sqlite3 import OperationalError, ProgrammingError
from typing import AsyncIterator

import aiosqlite

# DDL for table creation
_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL,
    path        TEXT    NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    settings_json TEXT  DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS repeater_entries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id          INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    tab_name            TEXT    NOT NULL DEFAULT 'Tab',
    method              TEXT    NOT NULL,
    url                 TEXT    NOT NULL,
    request_headers     TEXT    DEFAULT '',
    request_body        TEXT    DEFAULT '',
    response_status     INTEGER DEFAULT NULL,
    response_headers    TEXT    DEFAULT '',
    response_body       TEXT    DEFAULT '',
    timestamp           TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Repeater tabs: one row per open tab. `repeater_entries` above is send
-- HISTORY (append-only, one row per send) and is not a tab registry: deriving
-- the tab set from its last rows made a closed tab reappear after a restart,
-- because closing only forgot the tab in memory. `tab_uid` is the stable
-- identity generated once per tab and kept for its lifetime (the same idea as
-- scanner_tabs/intruder_state): `tab_name` is cosmetic and user-renameable, so
-- upserting by name would let two tabs with one name overwrite each other.
CREATE TABLE IF NOT EXISTS repeater_tabs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id   INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    tab_uid      TEXT    NOT NULL DEFAULT '',
    tab_name     TEXT    NOT NULL DEFAULT 'Tab',
    request_text TEXT    NOT NULL DEFAULT '',
    sort_order   INTEGER NOT NULL DEFAULT 0,
    updated_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS intruder_results (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id          INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    attack_id           TEXT    NOT NULL,
    request_number      INTEGER NOT NULL DEFAULT 0,
    payload_values      TEXT    DEFAULT '[]',
    request_raw         TEXT    DEFAULT '',
    response_status     INTEGER DEFAULT NULL,
    response_length     INTEGER DEFAULT NULL,
    response_time_ms    INTEGER DEFAULT NULL,
    error               TEXT    DEFAULT NULL,
    timestamp           TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS intruder_state (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tab_name        TEXT    NOT NULL DEFAULT 'Intruder',
    template        TEXT    NOT NULL DEFAULT '',
    attack_type     TEXT    NOT NULL DEFAULT 'sniper',
    payloads_json   TEXT    NOT NULL DEFAULT '[[]]',
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- NOTE: tab_uid columns on intruder_state/intruder_results are NOT created
-- here for the same reason as scanner_tabs.tab_uid below — CREATE TABLE IF
-- NOT EXISTS is a no-op against a pre-existing (legacy) table, so an index
-- referencing tab_uid at this point could fail with "no such column". Both
-- columns are added via ALTER TABLE migrations further down, before their
-- indexes are created.

CREATE TABLE IF NOT EXISTS scanner_tabs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tab_uid     TEXT    NOT NULL DEFAULT '',
    tab_name    TEXT    NOT NULL DEFAULT 'Scan',
    target_url  TEXT    NOT NULL DEFAULT '',
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- NOTE: the unique index on scanner_tabs.tab_uid is NOT created here.
-- For a legacy DB (table already exists without the tab_uid column),
-- CREATE TABLE IF NOT EXISTS above is a no-op, so an index on tab_uid
-- run at this point would fail with "no such column: tab_uid" — the
-- ALTER TABLE migration that adds the column hasn't run yet (it runs
-- after this executescript, below). The index is created once, after
-- that migration, near the bottom of init_db().

CREATE TABLE IF NOT EXISTS vulnerabilities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id      INTEGER REFERENCES projects(id) ON DELETE CASCADE,
    scan_tab_uid    TEXT    DEFAULT '',
    scan_session_id TEXT    DEFAULT '',
    type            TEXT    NOT NULL,
    name            TEXT    NOT NULL DEFAULT '',
    severity        TEXT    NOT NULL DEFAULT 'info',
    host            TEXT    NOT NULL,
    url             TEXT    NOT NULL,
    parameter       TEXT    DEFAULT '',
    payload         TEXT    DEFAULT '',
    evidence        TEXT    DEFAULT '',
    description     TEXT    DEFAULT '',
    cwe             TEXT    DEFAULT '',
    remediation     TEXT    DEFAULT '',
    mitre_attack    TEXT    DEFAULT '',
    request_raw     TEXT    DEFAULT '',
    response_raw    TEXT    DEFAULT '',
    false_positive  INTEGER NOT NULL DEFAULT 0,
    timestamp       TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS site_map (
    id              TEXT    PRIMARY KEY,
    host            TEXT    NOT NULL,
    path            TEXT    NOT NULL,
    methods         TEXT    NOT NULL DEFAULT '[]',
    request_count   INTEGER NOT NULL DEFAULT 0,
    last_seen       TEXT    NOT NULL,
    in_scope        INTEGER NOT NULL DEFAULT 0,
    -- Who found this endpoint: '' for real proxy traffic / spider, 'recon' for the
    -- AI discovery screen. The tree shows a badge for recon finds and can filter them.
    source          TEXT    NOT NULL DEFAULT '',
    -- Registry metadata (2026-12-17): what a scan / prioritiser needs to know about
    -- a URL besides "it exists". Filled by Recon, the crawler, the scanner and traffic
    -- via SiteMap.record_metadata(); never response bodies or model scores.
    first_seen      TEXT    NOT NULL DEFAULT '',
    last_status     INTEGER,
    last_size       INTEGER,
    content_type    TEXT    NOT NULL DEFAULT '',
    last_crawled_at TEXT    NOT NULL DEFAULT '',
    has_form        INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_site_map_host_path ON site_map (host, path);

-- The Recon module's own report: subdomains (with IP/CDN/source), endpoints
-- (status/size/type), real IP and param-fuzz hits. Before this table the tables
-- existed only in the process (`_RECON_SNAPSHOTS`): a restart or a project
-- switch re-read the project and left them empty, even though the SiteMap kept
-- the hosts/paths. One row per domain — the latest run wins.
CREATE TABLE IF NOT EXISTS recon_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    domain      TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
    report      TEXT NOT NULL DEFAULT '{}'
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_recon_reports_domain ON recon_reports (domain);

-- Persisted spider crawl results per host: pages, forms, endpoints, JS files.
-- The crawler used to keep its last result in a process-level dict, so after a
-- restart Scanner and Target crawled the same host again.
CREATE TABLE IF NOT EXISTS crawl_cache (
    host        TEXT PRIMARY KEY,
    crawled_at  TEXT NOT NULL DEFAULT (datetime('now')),
    result      TEXT NOT NULL DEFAULT '{}'
);

-- Generic per-project key/value settings (e.g. "proxy.enforce_scope").
-- Lives in the project .db file itself so it travels with the project,
-- unlike pentool's global ~/.config/pentool/config.yaml.
CREATE TABLE IF NOT EXISTS project_settings (
    key     TEXT PRIMARY KEY,
    value   TEXT NOT NULL DEFAULT ''
);
"""


async def init_db(db_path: str) -> None:
    """Create DB tables if they do not exist.

    Args:
        db_path: Path to the SQLite file.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    from pentool.utils.aiosql_daemon import make_aiosqlite_daemon

    _raw_db = make_aiosqlite_daemon(aiosqlite.connect(db_path))
    async with _raw_db as db:
        await db.executescript(_SCHEMA)
        await db.commit()
        # Migration: add new columns to vulnerabilities (for old DBs)
        _new_vuln_cols = [
            ("name", "TEXT NOT NULL DEFAULT ''"),
            ("payload", "TEXT DEFAULT ''"),
            ("description", "TEXT DEFAULT ''"),
            ("cwe", "TEXT DEFAULT ''"),
            ("remediation", "TEXT DEFAULT ''"),
            ("mitre_attack", "TEXT DEFAULT ''"),
            ("request_raw", "TEXT DEFAULT ''"),
            ("response_raw", "TEXT DEFAULT ''"),
        ]
        for col_name, col_def in _new_vuln_cols:
            try:
                await db.execute(f"ALTER TABLE vulnerabilities ADD COLUMN {col_name} {col_def}")
            except (OperationalError, ProgrammingError):
                pass  # Column already exists — expected

        # Migration: add request_number to intruder_results (for old DBs)
        try:
            await db.execute("ALTER TABLE intruder_results ADD COLUMN request_number INTEGER NOT NULL DEFAULT 0")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected

        # Migration: add response_raw to intruder_results (for detail panel)
        try:
            await db.execute("ALTER TABLE intruder_results ADD COLUMN response_raw TEXT DEFAULT NULL")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected

        # Migration: add scan_tab_uid/scan_session_id to vulnerabilities (for
        # old DBs) — scopes findings to the scan tab/run that discovered them,
        # instead of every tab showing every finding ever saved to this DB.
        for col_name, col_def in (
            ("scan_tab_uid", "TEXT DEFAULT ''"),
            ("scan_session_id", "TEXT DEFAULT ''"),
        ):
            try:
                await db.execute(f"ALTER TABLE vulnerabilities ADD COLUMN {col_name} {col_def}")
            except (OperationalError, ProgrammingError):
                pass  # Column already exists — expected

        # Migration: add tab_uid to scanner_tabs (for old DBs) — stable
        # identity for a tab across app restarts, instead of upserting by
        # tab_name (which resets to "Scan 1", "Scan 2"... every restart and
        # can silently overwrite/merge a different tab's saved row).
        try:
            await db.execute("ALTER TABLE scanner_tabs ADD COLUMN tab_uid TEXT DEFAULT ''")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected
        try:
            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_scanner_tabs_uid ON scanner_tabs (tab_uid)")
        except (OperationalError, ProgrammingError):
            pass

        # Migration: add tab_uid to intruder_state/intruder_results (for old
        # DBs) — Intruder becomes multi-tab (mirrors Scanner's tab_uid
        # pattern above): a stable identity generated once per tab and kept
        # for its lifetime, persisted/restored independently of tab_name
        # (which is cosmetic and user-renameable). Upserting intruder_state
        # by tab_name alone (the old single-tab behavior) would let two
        # differently-uid'd tabs sharing a name silently overwrite each
        # other's saved template/payloads.
        try:
            await db.execute("ALTER TABLE intruder_state ADD COLUMN tab_uid TEXT DEFAULT ''")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected
        try:
            await db.execute("ALTER TABLE intruder_state ADD COLUMN target_url TEXT DEFAULT ''")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected
        try:
            await db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_intruder_state_uid ON intruder_state (tab_uid)")
        except (OperationalError, ProgrammingError):
            pass
        try:
            await db.execute("ALTER TABLE intruder_results ADD COLUMN tab_uid TEXT DEFAULT ''")
        except (OperationalError, ProgrammingError):
            pass  # Column already exists — expected

        await db.commit()

        # ── Performance indexes ──────────────────────────────────────────
        # These are NOT in the initial _SCHEMA because CREATE INDEX IF NOT
        # EXISTS is safe to run after the table exists — unlike ALTER TABLE
        # migrations, they don't depend on column existence.
        _extra_indexes = [
            # requests table (HttpStorage): common query patterns
            "CREATE INDEX IF NOT EXISTS idx_requests_id_ts ON requests (id DESC)",
            "CREATE INDEX IF NOT EXISTS idx_requests_host ON requests (host)",
            "CREATE INDEX IF NOT EXISTS idx_requests_method ON requests (method)",
            "CREATE INDEX IF NOT EXISTS idx_requests_status ON requests (status_code)",
            # intruder_results: filtering by attack_id
            "CREATE INDEX IF NOT EXISTS idx_intruder_results_attack ON intruder_results (attack_id)",
            # Partial index: an empty tab_uid means "the tab is not saved yet",
            # not a conflicting row (otherwise a second INSERT with '' would fail).
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_repeater_tabs_uid ON repeater_tabs (tab_uid) WHERE tab_uid != ''",
            # vulnerabilities: filtering by host/url/severity
            "CREATE INDEX IF NOT EXISTS idx_vulns_host ON vulnerabilities (host)",
            "CREATE INDEX IF NOT EXISTS idx_vulns_severity ON vulnerabilities (severity)",
            "CREATE INDEX IF NOT EXISTS idx_vulns_type ON vulnerabilities (type)",
        ]
        for _idx_sql in _extra_indexes:
            try:
                await db.execute(_idx_sql)
            except (OperationalError, ProgrammingError):
                pass  # best-effort — index creation on a busy DB can fail

        await db.commit()


@asynccontextmanager
async def get_db(db_path: str) -> AsyncIterator[aiosqlite.Connection]:
    """Context manager for obtaining a DB connection.

    Sets WAL journal mode + a busy_timeout so a short overlap with another
    writer to the same file (e.g. HttpStorage committing a captured Proxy
    request while an Intruder attack result is being saved) waits and
    retries instead of immediately raising "database is locked" — WAL lets
    one writer + many readers proceed concurrently rather than serializing
    on the default rollback-journal locking. HttpStorage already sets WAL
    itself; this makes every other get_db() caller (Intruder/Scanner/
    Repeater repositories) consistent with it against the same file.

    Args:
        db_path: Path to the SQLite file.

    Yields:
        aiosqlite.Connection object.
    """
    from pentool.utils.aiosql_daemon import make_aiosqlite_daemon

    _raw_db = make_aiosqlite_daemon(aiosqlite.connect(db_path))
    async with _raw_db as db:
        db.row_factory = aiosqlite.Row
        await db.execute("PRAGMA foreign_keys = ON")
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        yield db


def init_db_sync(db_path: str) -> None:
    """Synchronous wrapper over init_db for use in CLI.

    Args:
        db_path: Path to the SQLite file.
    """
    asyncio.run(init_db(db_path))


async def get_project_setting(db_path: str, key: str, default: str | None = None) -> str | None:
    """Read a single per-project key/value setting from `project_settings`.

    Returns `default` if the key is missing or the table/column doesn't
    exist yet (e.g. a brand-new .db before init_db() has run).
    """
    try:
        async with aiosqlite.connect(db_path) as db:
            async with db.execute("SELECT value FROM project_settings WHERE key = ?", (key,)) as cur:
                row = await cur.fetchone()
                return row[0] if row else default
    except Exception:
        return default


async def set_project_setting(db_path: str, key: str, value: str) -> None:
    """Upsert a single per-project key/value setting into `project_settings`."""
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "INSERT INTO project_settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await db.commit()
