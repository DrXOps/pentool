"""Unit tests for pentool/tui/widgets/module_tabs.py."""

from __future__ import annotations

from unittest.mock import MagicMock, Mock, patch

from textual.css.query import NoMatches

from pentool.tui import module_catalog
from pentool.tui.widgets.module_tabs import BASIC_MODULES, MODULES, ModuleTabs


def _make_tabs() -> ModuleTabs:
    with patch("textual.widget.Widget.__init__", return_value=None):
        t = ModuleTabs.__new__(ModuleTabs)
    t._classes = set()
    t.styles = MagicMock()
    return t


class TestConstants:
    def test_modules_have_ids_and_labels(self) -> None:
        assert len(MODULES) >= 8
        for mod_id, label in MODULES:
            assert mod_id
            assert label

    def test_switch_hotkeys_come_from_the_catalog(self) -> None:
        letters = [module.hotkey for module in module_catalog.CATALOG if module.hotkey]
        assert letters, "no module has a switch letter"
        assert len(letters) == len(set(letters))

    def test_basic_modules_defined(self) -> None:
        assert "dashboard" in BASIC_MODULES
        assert "proxy" in BASIC_MODULES
        assert "settings" in BASIC_MODULES
        assert "scanner" not in BASIC_MODULES


class TestInit:
    def test_css_loaded(self) -> None:
        with patch("textual.widget.Widget.__init__", return_value=None):
            t = ModuleTabs.__new__(ModuleTabs)
        assert len(t.DEFAULT_CSS) > 0


class TestSetMode:
    def test_set_mode_basic_hides_non_basic(self) -> None:
        t = _make_tabs()

        # Build fake tabs with q1-able children
        fake_tabs = MagicMock()

        def fake_q1(sel, cls):
            if sel == "#module-tabs-inner":
                return fake_tabs
            tab = MagicMock()
            tab.styles = MagicMock()
            return tab

        t.query_one = fake_q1
        t.set_mode("basic")
        # for scanner (non-basic), display=none
        fake_tabs.query_one.assert_called()

    def test_set_mode_full_shows_all(self) -> None:
        t = _make_tabs()
        tabs_by_id: dict[str, MagicMock] = {}
        for mod_id, _label in MODULES:
            tab = MagicMock()
            tab.styles = MagicMock()
            tab.styles.display = "none" if mod_id not in BASIC_MODULES else "block"
            tabs_by_id[f"tab-{mod_id}"] = tab
        fake_tabs = MagicMock()
        fake_tabs.query_one = lambda sel, cls=None: tabs_by_id[sel.lstrip("#")]
        t.query_one = lambda sel, cls=None: fake_tabs if sel == "#module-tabs-inner" else None

        t.set_mode("full")

        # Every tab, including the non-basic scanner tab, must become visible.
        assert "tab-scanner" in tabs_by_id
        assert tabs_by_id["tab-scanner"].styles.display != "none"
        for tab_id, tab in tabs_by_id.items():
            assert tab.styles.display != "none", tab_id
        fake_tabs.refresh.assert_called_once()

    def test_set_mode_handles_exception(self) -> None:
        t = _make_tabs()
        # The panel is not in the tree — exactly `NoMatches` (ADR-6 clause 4), not any error.
        t.query_one = Mock(side_effect=NoMatches())
        with patch("pentool.tui.widgets.module_tabs.logger") as mock_logger:
            t.set_mode("basic")

        mock_logger.debug.assert_called_once()
        assert mock_logger.debug.call_args[0][0] == "tabs: mode %r not applied at all: %s"
        assert mock_logger.debug.call_args[0][1] == "basic"
        assert isinstance(mock_logger.debug.call_args[0][2], NoMatches)


class TestSetModuleLocked:
    def _tabs_with_tab(self) -> tuple[ModuleTabs, MagicMock]:
        t = _make_tabs()
        fake_tab = MagicMock()
        fake_tab.styles = MagicMock()
        fake_tabs = MagicMock()
        fake_tabs.query_one = lambda sel, cls: fake_tab
        t.query_one = lambda sel, cls: fake_tabs if sel == "#module-tabs-inner" else fake_tab
        return t, fake_tab

    def test_lock_adds_class_and_a_true_tooltip(self) -> None:
        t, fake_tab = self._tabs_with_tab()

        t.set_module_locked("scanner", True)

        fake_tab.add_class.assert_called_once_with("tab-locked")
        tooltip = fake_tab.tooltip
        assert "PRO feature" in tooltip
        assert "Settings → License" in tooltip
        # The old tooltip sent the user to a CLI command that does not exist.
        assert "pentool license" not in tooltip

    def test_unlock_removes_class(self) -> None:
        t, fake_tab = self._tabs_with_tab()

        t.set_module_locked("scanner", False)

        fake_tab.remove_class.assert_called_once_with("tab-locked")
        assert fake_tab.tooltip is None

    def test_lock_handles_exception(self) -> None:
        t = _make_tabs()
        # The tab is not in the tree — exactly `NoMatches` (ADR-6 clause 4).
        t.query_one = Mock(side_effect=NoMatches())
        with patch("pentool.tui.widgets.module_tabs.logger") as mock_logger:
            t.set_module_locked("recon", True)

        mock_logger.debug.assert_called_once()
        assert mock_logger.debug.call_args[0][0] == "tabs: %s lock %s not applied: %s"
        assert mock_logger.debug.call_args[0][1] == "recon"
        assert mock_logger.debug.call_args[0][2] is True
        assert isinstance(mock_logger.debug.call_args[0][3], NoMatches)


class TestFlash:
    def test_flash_updates_tooltip(self) -> None:
        t = _make_tabs()
        tip = MagicMock()
        t.query_one = lambda sel, cls: tip if sel == "#tooltip2" else None
        # patch set_timer as it needs live app
        t.set_timer = Mock(name="set_timer")

        t.flash("Test message")
        tip.update.assert_called_once()
        assert "[$primary]" in tip.update.call_args[0][0] or "$primary" in tip.update.call_args[0][0]
        assert tip.display is True

    def test_flash_severity_error(self) -> None:
        t = _make_tabs()
        tip = MagicMock()
        t.query_one = lambda sel, cls: tip if sel == "#tooltip2" else None
        t.set_timer = Mock()

        t.flash("Error", severity="error")
        assert "$error" in tip.update.call_args[0][0]

    def test_flash_handles_exception(self) -> None:
        t = _make_tabs()
        # The tabs row is not in the tree — exactly `NoMatches` (ADR-6 clause 4).
        t.query_one = Mock(side_effect=NoMatches())
        t.set_timer = Mock()
        with patch("pentool.tui.widgets.module_tabs.logger") as mock_logger:
            t.flash("hi")

        mock_logger.debug.assert_called_once()
        assert mock_logger.debug.call_args[0][0] == "tabs: flash %r not shown: %s"
        assert mock_logger.debug.call_args[0][1] == "hi"
        assert isinstance(mock_logger.debug.call_args[0][2], NoMatches)
        t.set_timer.assert_not_called()
        assert not hasattr(t, "_tooltip2_timer")


class TestHideTooltip:
    def test_hide_tooltip_clears(self) -> None:
        t = _make_tabs()
        tip = MagicMock()
        t.query_one = lambda sel, cls: tip if sel == "#tooltip2" else None
        t._hide_tooltip2()
        tip.update.assert_called_once_with("")
        assert tip.display is False
        assert t._tooltip2_timer is None

    def test_hide_tooltip_handles_exception(self) -> None:
        t = _make_tabs()
        # The tooltip is not in the tree — exactly `NoMatches` (ADR-6 clause 4).
        t.query_one = Mock(side_effect=NoMatches())
        t._tooltip2_timer = Mock()
        with patch("pentool.tui.widgets.module_tabs.logger") as mock_logger:
            t._hide_tooltip2()  # should not raise

        mock_logger.debug.assert_called_once()
        assert mock_logger.debug.call_args[0][0] == "tabs: flash not hidden: %s"
        assert isinstance(mock_logger.debug.call_args[0][1], NoMatches)
        # The timer reference is cleared even when the tooltip widget is gone.
        assert t._tooltip2_timer is None


class TestMessage:
    def test_module_selected_message(self) -> None:
        from pentool.tui.messages import ModuleSelected

        msg = ModuleSelected("repeater")
        assert msg.module_id == "repeater"
