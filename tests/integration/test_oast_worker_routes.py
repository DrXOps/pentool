"""Worker-side contract test for the OAST collaborator routes (release 0.6.3).

The Cloudflare Worker is TypeScript (`pentool-backend/worker/src/`), so the route
behaviour is exercised where it lives: `oast_worker_harness.cjs` loads the worker
bundled by the worker's own esbuild, drives `worker.fetch` in-process and backs
the D1 binding with node:sqlite seeded from `src/oast/schema.sql`.

The schema and wiring tests below need nothing but Python; the route test needs
Node >= 22.5 (for `node:sqlite`) and the worker's `node_modules` (for esbuild) and
is skipped otherwise, so a checkout without them still gets a green suite.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

# tests/integration/test_oast_worker_routes.py -> <workspace>/pentool-backend/worker
_WORKSPACE = Path(__file__).resolve().parents[3]
_WORKER = _WORKSPACE / "pentool-backend" / "worker"
_SCHEMA = _WORKER / "src" / "oast" / "schema.sql"
_ROUTES = _WORKER / "src" / "oast" / "routes.ts"
_INDEX = _WORKER / "src" / "index.ts"
_ESBUILD = _WORKER / "node_modules" / "esbuild" / "bin" / "esbuild"
_HARNESS = Path(__file__).resolve().parent / "oast_worker_harness.cjs"
_NODE = shutil.which("node")


def test_oast_schema_defines_tables_and_index() -> None:
    """D1 schema §4: oast_tokens, oast_interactions and the (token, id) index."""
    sql = _SCHEMA.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS oast_tokens" in sql
    assert "licence_hash TEXT PRIMARY KEY" in sql
    assert "token TEXT NOT NULL UNIQUE" in sql
    assert "CREATE TABLE IF NOT EXISTS oast_interactions" in sql
    assert "id INTEGER PRIMARY KEY AUTOINCREMENT" in sql
    assert "CREATE INDEX IF NOT EXISTS idx_oast_int_token ON oast_interactions (token, id)" in sql
    # The worker reads/writes every column the API returns.
    for column in ("ts INTEGER NOT NULL", "method TEXT", "path TEXT", "query TEXT", "ip TEXT", "ua TEXT"):
        assert column in sql, f"missing column {column!r}"


def test_oast_routes_are_wired_into_the_worker() -> None:
    """index.ts dispatches /api/collab/oast/* to the oast module; rejected rooms router is gone."""
    index = _INDEX.read_text(encoding="utf-8")
    routes = _ROUTES.read_text(encoding="utf-8")
    assert 'from "./oast/routes"' in index, "index.ts must import the oast routes module"
    assert "handleOast(request, env, url)" in index, "index.ts must call handleOast"
    assert "handleCollab" not in index, "the rejected team_collab rooms handler must be gone"
    assert "team_collab" not in index, "team_collab must not be granted by the worker plans/features"
    for packet in ("/api/collab/oast/token", "/api/collab/oast/interactions", "/api/collab/oast/c/"):
        assert packet in routes, f"routes.ts must handle {packet}"


def _node_has_sqlite() -> bool:
    if not _NODE:
        return False
    probe = subprocess.run(
        [_NODE, "-e", "require('node:sqlite')"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return probe.returncode == 0


@pytest.mark.skipif(not _NODE, reason="node is not installed")
@pytest.mark.skipif(not _ESBUILD.exists(), reason="worker node_modules (esbuild) are not installed")
@pytest.mark.skipif(not _node_has_sqlite(), reason="node:sqlite needs Node >= 22.5")
def test_oast_worker_routes_contract() -> None:
    """Token/interactions/capture routes against a real D1-shaped SQLite database."""
    # Built next to the test, not in the OS temp dir: esbuild has to write the
    # bundle and sandboxed runs may not allow writes outside the checkout.
    build_dir = Path(__file__).resolve().parent / ".oast-build"
    build_dir.mkdir(exist_ok=True)
    bundle = build_dir / "worker-index.cjs"
    try:
        build = subprocess.run(
            [
                _NODE,
                str(_ESBUILD),
                "src/index.ts",
                "--bundle",
                "--format=cjs",
                "--platform=node",
                f"--outfile={bundle}",
            ],
            cwd=str(_WORKER),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert build.returncode == 0, f"esbuild failed:\n{build.stdout}\n{build.stderr}"

        run = subprocess.run(
            [_NODE, str(_HARNESS), str(bundle), str(_SCHEMA)],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
        assert run.returncode == 0, f"OAST route harness failed:\n{run.stdout}\n{run.stderr}"
        assert "OAST worker routes: OK" in run.stdout
    finally:
        bundle.unlink(missing_ok=True)
        try:
            build_dir.rmdir()
        except OSError:
            pass  # another concurrent test run is still using the directory
