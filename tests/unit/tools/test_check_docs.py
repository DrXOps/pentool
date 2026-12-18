"""Docs guard: development documents must not live under the published `docs/` tree.

`tools/check_docs.py` reads the real tree from its module-level ROOT/DOCS/DEVELOP;
these tests point those at a temporary tree and exercise the check rules directly:
dev-looking subdirectories (docs/design, docs/devops, docs/marketing, docs/audits,
docs/plans, docs/reports) and dev-looking text inside any `docs/**` file are flagged,
while product docs (including `docs/i18n/**`) pass.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parents[3] / "tools" / "check_docs.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_docs", _TOOL)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def tree(tmp_path: Path):
    """A minimal valid layout: one product doc, one i18n doc, an empty index."""
    check_docs = _load()
    (tmp_path / "docs" / "i18n" / "en").mkdir(parents=True)
    (tmp_path / "docs" / "USER_GUIDE.md").write_text("# Guide\nProduct only.\n", encoding="utf-8")
    (tmp_path / "docs" / "i18n" / "en" / "README.md").write_text("# Readme\nLanguages and install.\n", encoding="utf-8")
    (tmp_path / "develop" / "plans").mkdir(parents=True)
    (tmp_path / "develop" / "README.md").write_text("# Разработка\n", encoding="utf-8")
    (tmp_path / "develop" / "DONE.md").write_text("", encoding="utf-8")
    check_docs.ROOT = tmp_path
    check_docs.DOCS = tmp_path / "docs"
    check_docs.DEVELOP = tmp_path / "develop"
    return check_docs, tmp_path


def _run(tree, capsys) -> tuple[int, str]:
    check_docs, _root = tree
    code = check_docs.main()
    captured = capsys.readouterr()
    return code, captured.err


def test_product_docs_and_i18n_pass(tree, capsys):
    code, err = _run(tree, capsys)
    assert code == 0, err
    assert err == ""


@pytest.mark.parametrize("subdir", ["design", "devops", "marketing", "audits", "plans", "reports"])
def test_dev_subdirectory_under_docs_is_flagged(tree, capsys, subdir):
    _check_docs, root = tree
    (root / "docs" / subdir).mkdir()
    (root / "docs" / subdir / "2026-12-18-note.md").write_text("# Note\n", encoding="utf-8")
    code, err = _run(tree, capsys)
    assert code == 1
    assert f"docs/{subdir}/2026-12-18-note.md" in err
    assert "каталог про разработку" in err


@pytest.mark.parametrize("marker", ["план работ", "статус: в работе", "## этап", "реестр находок"])
def test_dev_marker_in_nested_product_doc_is_flagged(tree, capsys, marker):
    _check_docs, root = tree
    nested = root / "docs" / "i18n" / "ru" / "GUIDE.md"
    nested.parent.mkdir(parents=True)
    nested.write_text(f"# Гид\n{marker}\n", encoding="utf-8")
    code, err = _run(tree, capsys)
    assert code == 1
    assert "docs/i18n/ru/GUIDE.md" in err
    assert "документ про разработку" in err


def test_dev_marker_at_top_level_is_flagged(tree, capsys):
    _check_docs, root = tree
    (root / "docs" / "ROADMAP.md").write_text("# Roadmap\nплан работ\n", encoding="utf-8")
    code, err = _run(tree, capsys)
    assert code == 1
    assert "docs/ROADMAP.md" in err
