"""Common pytest fixtures for PenTool tests.

All fixtures use pytest_asyncio in STRICT mode.
Async fixtures are declared with @pytest_asyncio.fixture.
"""

from __future__ import annotations

import os
import tempfile

# Tests write the log to /tmp, not to the real ~/.config/pentool/logs/:
# one DEBUG record per probe to a file on 9p made the run three times slower.
os.environ.setdefault("PENTOOL_LOG_FILE", str(__import__("pathlib").Path(tempfile.gettempdir()) / "pentool-tests.log"))
os.environ.setdefault("PENTOOL_LOG_LEVEL", "WARNING")

from pathlib import Path

# Audit A4 (develop/plans/tui-lifecycle-audit.md): tests must never touch the
# live profile. pentool.core.config creates LOGS_DIR at import time, so HOME /
# USERPROFILE are redirected to a temp home BEFORE any pentool import.
LIVE_HOME = Path(os.path.expanduser("~"))
LIVE_CONFIG_DIR = LIVE_HOME / ".config" / "pentool"


def _live_state():
    return (LIVE_CONFIG_DIR.exists(), LIVE_CONFIG_DIR.stat().st_mtime if LIVE_CONFIG_DIR.exists() else None)


LIVE_CONFIG_STATE = _live_state()
TEST_HOME = Path(tempfile.gettempdir()) / "pentool-test-home"
TEST_HOME.mkdir(parents=True, exist_ok=True)
os.environ["HOME"] = str(TEST_HOME)
os.environ["USERPROFILE"] = str(TEST_HOME)
from unittest.mock import MagicMock  # noqa: E402

# PRO package paths are now extended automatically by pentool/__init__.py
# (_bootstrap_pro) for both dev checkout (pro/ submodule) and the installed
# end-user package (~/.pentool/pro/). No manual __path__ manipulation needed here.
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from pentool.core.config import Config, override_config  # noqa: E402
from pentool.core.db_schema import init_db  # noqa: E402
from pentool.utils.parser import ParsedRequest, ParsedResponse  # noqa: E402


@pytest.fixture(scope="session")
def live_profile_snapshot():
    """Audit A4 guard: live ~/.config/pentool state captured before any test ran."""
    return {"dir": LIVE_CONFIG_DIR, "state": LIVE_CONFIG_STATE, "test_home": TEST_HOME}


@pytest.fixture(scope="session", autouse=True)
def _live_profile_unchanged():
    """Fail the session if any test created or modified the live config dir (A4)."""
    yield
    assert _live_state() == LIVE_CONFIG_STATE, "tests touched the live ~/.config/pentool"


def has_scanner_module():
    """Check if scanner module (PRO) is available."""
    try:
        import pentool.modules.scanner  # noqa: F401

        return True
    except ImportError:
        return False


pytest_skip_if_no_scanner = pytest.mark.skipif(not has_scanner_module(), reason="Scanner module (PRO) not available")


def pytest_collection_modifyitems(config, items):
    """Automatically skip tests that import scanner if module not available."""
    if has_scanner_module():
        return

    skip_scanner = pytest.mark.skip(reason="Scanner module (PRO) not available")

    for item in items:
        # Skip if test file imports from pentool.modules.scanner
        if "test_spider.py" in str(item.fspath):
            # test_spider has scanner-dependent tests
            if any(name in item.nodeid for name in ["TestPayloadsLoader", "TestActiveChecksInit"]):
                item.add_marker(skip_scanner)

        # Skip tests that import scanner APIs
        if "test_project_persistence.py" in str(item.fspath):
            if "ScannerAPI" in item.nodeid:
                item.add_marker(skip_scanner)

        # Skip TUI tests that try to load scanner screen.tcss
        if any(name in str(item.fspath) for name in ["test_live_dashboard.py", "test_message_storm.py"]):
            item.add_marker(skip_scanner)


@pytest.fixture(autouse=True)
def _pin_clean_session_license():
    """Deterministic license state for every test regardless of file order.

    `pentool.core.license._session_license` is a process-global module cache.
    Some suites (scan_engine_resume, ssti, xxe, jwt_none, rce, ...) force a
    PRO session; others (test_license) reset it to free. Without a central
    reset, a suite that leaves the cache set could leak that value into a
    later file and change its expectations — a cross-file race. This autouse
    fixture pins the cache to a clean `None` (free) start before EVERY test;
    any suite that needs PRO sets it itself via its own autouse fixture.
    """
    import pentool.core.license as lic_mod

    saved = lic_mod._session_license
    lic_mod._session_license = None
    yield
    lic_mod._session_license = saved


def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line("markers", "integration: integration tests (TUI, network)")
    config.addinivalue_line("markers", "snapshot: visual regression tests")
    config.addinivalue_line("markers", "slow: slow tests")


@pytest.fixture
def test_config(tmp_path: Path) -> Config:
    """Test configuration with isolated temporary paths.

    Installed via the context-managed override so the previous global Config
    is restored when the test ends — previously an unconditional set_config
    leaked this instance into the process-global singleton for every later
    test that doesn't build its own config (a cross-file state race), the same
    class of bug `_pin_clean_session_license` guards against for the license.
    """
    cfg = Config(
        proxy_host="127.0.0.1",
        proxy_port=19081,
        db_path=str(tmp_path / "test.db"),
        log_file=str(tmp_path / "test.log"),
        cert_dir=str(tmp_path / "certs"),
        plugins_dir=str(tmp_path / "plugins"),
        scope=[],
        intercept_enabled=False,
    )
    with override_config(cfg):
        yield cfg


@pytest_asyncio.fixture
async def test_db(test_config: Config) -> str:
    """Initialized test database (tables created)."""
    await init_db(test_config.db_path)
    return test_config.db_path


@pytest_asyncio.fixture
async def http_storage(tmp_path: Path):
    """Ready HttpStorage with a temporary database."""
    from pentool.storage.http_storage import HttpStorage

    storage = HttpStorage()
    db_path = str(tmp_path / "history.db")
    await storage.init_db(db_path)
    yield storage
    await storage.close()


@pytest.fixture
def sample_request() -> ParsedRequest:
    """Typical GET request for tests."""
    return ParsedRequest(
        method="GET",
        url="http://example.com/api/users?page=1",
        headers={
            "Host": "example.com",
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/json",
        },
        body="",
    )


@pytest.fixture
def sample_post_request() -> ParsedRequest:
    """POST request with a body."""
    return ParsedRequest(
        method="POST",
        url="https://example.com/login",
        headers={
            "Host": "example.com",
            "Content-Type": "application/json",
            "Content-Length": "35",
        },
        body='{"username": "admin", "password": "secret"}',
    )


@pytest.fixture
def sample_response() -> ParsedResponse:
    """Typical 200 response."""
    return ParsedResponse(
        status=200,
        reason="OK",
        headers={
            "Content-Type": "application/json",
            "Content-Length": "42",
        },
        body='{"users": [{"id": 1, "name": "Alice"}]}',
    )


@pytest.fixture
def sample_404_response() -> ParsedResponse:
    """404 response."""
    return ParsedResponse(
        status=404,
        reason="Not Found",
        headers={"Content-Type": "text/html"},
        body="<h1>Not Found</h1>",
    )


@pytest.fixture
def mock_proxy_server():
    """Mock ProxyServer with standard behavior."""
    mock = MagicMock()
    mock.is_running = True  # @property on ProxyServer, not callable
    mock.port = 8080
    mock.host = "127.0.0.1"
    mock.intercept_enabled = False
    mock.scope = []
    mock.match_replace_rules = []
    mock.requests = []
    mock.get_status.return_value = {
        "running": True,
        "host": "127.0.0.1",
        "port": 8080,
        "intercept_enabled": False,
        "scope": [],
        "rules_count": 0,
        "requests_count": 0,
        "waiting_count": 0,
    }
    mock.get_requests.return_value = []
    mock.get_scope.return_value = []  # Remove if not needed
    mock._find_request.return_value = None
    return mock
