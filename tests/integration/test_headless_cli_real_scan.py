"""End-to-end headless CLI scan against a local stub, gated by the PRO licence.

Drives the real command a CI job runs::

    pentool --config CFG --url http://127.0.0.1:PORT/?q=1 --headless \
            --check xss --output report.json --format json

The target is an in-process HTTP stub that reflects ``?q=`` verbatim, so the
scanner must actually find the reflected XSS and write it to the report.
FREE licence: the run is refused with a PRO hint and a non-zero exit code.
"""

from __future__ import annotations

import http.server
import json
import threading
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from click.testing import CliRunner

from pentool.cli.main import cli
from pentool.core.config import get_config, set_config
from pentool.core.license import LicenseInfo


class _StubHandler(http.server.BaseHTTPRequestHandler):
    """Reflects ?q= into an HTML page (XSS) and leaks a SQL error string."""

    def do_GET(self) -> None:  # noqa: N802 (http.server naming)
        q = parse_qs(urlparse(self.path).query).get("q", ["1"])[0]
        body = f"<html><body><p>Results for: {q}</p>"
        if "'" in q:
            body += "<div>You have an error in your SQL syntax near '" + q + "'</div>"
        body += "</body></html>"
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args: object) -> None:
        return None


@pytest.fixture
def stub_url() -> str:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/?q=1"
    finally:
        server.shutdown()
        server.server_close()


def _invoke_headless(tmp_path: Path, url: str) -> tuple[object, Path]:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        f"proxy_port: 19099\ndb_path: {tmp_path / 'project.db'}\nlog_file: {tmp_path / 'pentool.log'}\n",
        encoding="utf-8",
    )
    report = tmp_path / "report.json"
    result = CliRunner().invoke(
        cli,
        [
            "--config",
            str(cfg),
            "--url",
            url,
            "--headless",
            "--check",
            "xss",
            "--output",
            str(report),
            "--format",
            "json",
        ],
    )
    return result, report


def _stderr(result: object) -> str:
    # Click >= 8.2 exposes Result.stderr; older versions mix it into output.
    return getattr(result, "stderr", "") or result.output


def test_headless_free_licence_is_refused_with_exit_code_1(tmp_path, stub_url, monkeypatch):
    free = LicenseInfo(valid=False, plan="free", features=[])
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: free)
    previous = get_config()
    try:
        result, report = _invoke_headless(tmp_path, stub_url)
    finally:
        set_config(previous)

    assert result.exit_code == 1, f"FREE run must fail for CI; output={result.output!r}"
    err = _stderr(result).lower()
    assert "pro" in err and "licen" in err, f"no PRO/licence hint in stderr: {err!r}"
    assert not report.exists(), "a refused run must not write a report"


def test_headless_pro_licence_finds_xss_and_writes_report(tmp_path, stub_url, monkeypatch):
    pytest.importorskip("pentool.api.scanner_api", reason="PRO scanner module not installed")
    pro = LicenseInfo(valid=True, plan="pro", features=["scanner_pro"])
    monkeypatch.setattr("pentool.core.license.get_session_license", lambda: pro)
    previous = get_config()
    try:
        result, report = _invoke_headless(tmp_path, stub_url)
    finally:
        set_config(previous)

    assert result.exit_code == 0, f"PRO run failed; output={result.output!r} stderr={_stderr(result)!r}"
    assert report.exists(), "PRO run exited 0 but wrote no report"
    assert report.stat().st_size > 0, "report file is empty"
    findings = json.loads(report.read_text(encoding="utf-8"))
    assert findings, "report is valid JSON but contains no findings"
    assert any(f.get("type") == "xss" for f in findings), f"no XSS finding in report: {findings!r}"
