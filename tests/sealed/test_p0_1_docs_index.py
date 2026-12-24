"""Sealed acceptance tests for P0-1 — `develop/` docs index and the `check_docs` gate.

SPEC: pentool/develop/specs/P0-1-docs-index.md (§4 contract, §8 test strategy).

Contract under test:
- `python tools/check_docs.py` from the repo root exits 0 and prints the exact
  OK_LINE contract string from SPEC §4.1 on stdout with empty stderr.
- Every `develop/**/*.md` file is indexed from `develop/README.md`, except
  `README.md` files, `develop/DONE.md`, and the vendored docs corpus under
  `develop/agent-mcp/**/data/docs/`.
- The vendored exclusion is narrow: it must not hide ordinary development docs.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
_TOOL = REPO_ROOT / "tools" / "check_docs.py"

OK_LINE = "check_docs: OK — правила соблюдены"
UNINDEXED_SUFFIX = ": файл не указан в develop/README.md"

# §4.4: the 13 index targets (relative to develop/) that must be linked from
# develop/README.md once P0-1 is implemented.
# MCP-SPLIT M12 intentionally deleted develop/design/mcp-docs-server.md, so the
# remaining 12 protected documents are required; check_docs still validates the
# whole real develop tree via the index rule.
REQUIRED_INDEX_TARGETS = [
    "team-retro-2026-12-21.md",
    "qa/mcp-qa-2026-12-21.md",
    "qa/e2e-refresh-2026-12-21.md",
    "design/mcp-agent-surface.md",
    "devops/pr-body-0.6.3.md",
    "marketing/agent-mcp-catalog/awesome-mcp-servers-entry.md",
    "marketing/agent-mcp-catalog/social-post.md",
    "marketing/agent-mcp-catalog/submission-checklist.md",
    "marketing/agent-mcp-catalog/descriptions.md",
    "security/mcp-active-threat-model.md",
    "security/mcp-security-gate-2026-12-21.md",
    "specs/P0-1-docs-index.md",
]

# Link syntax used by the checker (SPEC §4.4): `](target.md)`.
_LINK = re.compile(r"\]\(([^)]+\.md)\)")


def _load():
    """Load a fresh instance of tools/check_docs.py (never share state between tests)."""
    spec = importlib.util.spec_from_file_location("check_docs_sealed_p0_1", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def synthetic(request):
    """Minimal synthetic tree in a temp dir: empty docs/, empty index, empty DONE.md.

    Uses pytest's `tmp_path` (SPEC §8). Some sandboxed Windows test runners cannot
    create subdirectories inside pytest's mode-0o700 temp root; in that case a
    private temp directory outside the repository is created and removed after
    the test. The repository tree is never written to either way.
    """
    fallback = False
    try:
        root = request.getfixturevalue("tmp_path")
    except OSError:
        fallback = True
        root = Path(tempfile.gettempdir()) / f"p0_1_docs_index_{uuid.uuid4().hex}"
        root.mkdir()

    try:
        check_docs = _load()
        (root / "docs").mkdir()
        (root / "develop").mkdir()
        (root / "develop" / "README.md").write_text("# Разработка\n", encoding="utf-8")
        (root / "develop" / "DONE.md").write_text("", encoding="utf-8")
        check_docs.ROOT = root
        check_docs.DOCS = root / "docs"
        check_docs.DEVELOP = root / "develop"
        yield check_docs, root
    finally:
        if fallback:
            shutil.rmtree(root, ignore_errors=True)


def _run(check_docs, capsys) -> tuple[int, str, str]:
    code = check_docs.main()
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# T1 — primary CLI acceptance: exit 0, exact OK line on stdout, empty stderr.
def test_check_docs_cli_exits_zero_and_prints_ok():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run(
        [sys.executable, "tools/check_docs.py"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.returncode == 0, (
        f"check_docs must exit 0; got {proc.returncode}\n"
        f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )
    assert proc.stdout.strip() == OK_LINE, f"unexpected stdout: {proc.stdout!r}"
    assert proc.stderr == "", f"stderr must be empty on a green run: {proc.stderr!r}"


# T2 — the real develop/ tree is fully indexed and the 13 documents are linked.
def test_real_develop_tree_is_fully_indexed(capsys):
    check_docs = _load()
    code, _out, err = _run(check_docs, capsys)
    assert code == 0, f"check_docs main() must return 0 on the real tree; stderr:\n{err}"
    assert err == "", f"stderr must be empty on a green run: {err!r}"

    develop = REPO_ROOT / "develop"
    readme = develop / "README.md"
    assert readme.is_file(), "develop/README.md must exist"
    readme_text = readme.read_text(encoding="utf-8")
    linked = {(develop / target).resolve() for target in _LINK.findall(readme_text)}
    missing = [rel for rel in REQUIRED_INDEX_TARGETS if (develop / rel).resolve() not in linked]
    assert missing == [], f"develop/README.md is missing index links for: {missing}"


# T3 — the vendored agent-mcp docs corpus is excluded from the index rule.
def test_vendored_agent_mcp_docs_are_excluded(synthetic, capsys):
    check_docs, root = synthetic
    vendored = (
        root
        / "develop"
        / "agent-mcp"
        / "src"
        / "pentool_agent_mcp"
        / "data"
        / "docs"
        / "installation.md"
    )
    vendored.parent.mkdir(parents=True)
    vendored.write_text("# Installation\n", encoding="utf-8")

    code, _out, err = _run(check_docs, capsys)
    assert code == 0, (
        "vendored docs under develop/agent-mcp/**/data/docs/ must be skipped by the "
        f"index rule; got exit {code}, stderr:\n{err}"
    )
    assert err == "", f"stderr must be empty for a vendored-only tree: {err!r}"
    assert "installation.md" not in err


# T4 — an ordinary unindexed development doc is still flagged, and linking fixes it.
def test_unindexed_development_doc_is_still_flagged(synthetic, capsys):
    check_docs, root = synthetic
    design_doc = root / "develop" / "design" / "foo.md"
    design_doc.parent.mkdir(parents=True)
    design_doc.write_text("# Foo design\n", encoding="utf-8")

    code, _out, err = _run(check_docs, capsys)
    assert code == 1, f"an unindexed develop doc must fail the gate; stderr:\n{err}"
    assert f"develop/design/foo.md{UNINDEXED_SUFFIX}" in err

    (root / "develop" / "README.md").write_text(
        "# Разработка\n\n- [foo](design/foo.md)\n", encoding="utf-8"
    )
    code, _out, err = _run(check_docs, capsys)
    assert code == 0, f"after indexing the doc the gate must pass; stderr:\n{err}"
    assert err == ""


# T5 — the vendored exclusion is narrow: only agent-mcp/**/data/docs/** is skipped.
@pytest.mark.parametrize(
    ("rel_path", "flagged"),
    [
        ("agent-mcp/NOTES.md", True),
        ("agent-mcp/src/pkg/docs/x.md", True),
        ("data/docs/x.md", True),
        ("agent-mcp-repo/notes.md", True),
        ("specs/P0-1-docs-index.md", True),
        ("agent-mcp/data/docs/x.md", False),
        ("agent-mcp/a/b/data/docs/x.md", False),
    ],
)
def test_exclusion_is_narrow(synthetic, capsys, rel_path, flagged):
    check_docs, root = synthetic
    doc = root / "develop" / rel_path
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text("# Doc\n", encoding="utf-8")

    code, _out, err = _run(check_docs, capsys)
    if flagged:
        assert code == 1, (
            f"develop/{rel_path} is a development doc and must be flagged; stderr:\n{err}"
        )
        assert f"develop/{rel_path}{UNINDEXED_SUFFIX}" in err
    else:
        assert code == 0, (
            f"develop/{rel_path} is a vendored docs file and must be skipped; "
            f"stderr:\n{err}"
        )
        assert err == ""


# T6 — rule 3 (broken index links) is untouched by the change.
def test_broken_index_link_is_reported(synthetic, capsys):
    check_docs, root = synthetic
    (root / "develop" / "README.md").write_text(
        "# Разработка\n\n- [missing](missing.md)\n", encoding="utf-8"
    )

    code, _out, err = _run(check_docs, capsys)
    assert code == 1, f"a broken index link must fail the gate; stderr:\n{err}"
    assert "ссылка в никуда — missing.md" in err
