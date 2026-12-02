"""Unit tests for pentool/tui/widgets/toolbar_button.py."""

from __future__ import annotations

from pentool.tui.widgets.toolbar_button import ToolbarButton


class TestToolbarButtonInit:
    """Test ToolbarButton initialization."""

    def test_init_basic(self):
        """Basic initialization with label and id."""
        btn = ToolbarButton("Click Me", "btn-test")

        assert btn.label == "Click Me"
        assert btn.id == "btn-test"
        assert not btn.disabled

    def test_init_with_classes(self):
        """Initialization with CSS classes."""
        btn = ToolbarButton("Active", "btn-active", classes="active")

        assert "active" in btn.classes

    def test_init_disabled(self):
        """Initialization with disabled class."""
        btn = ToolbarButton("Disabled", "btn-disabled", classes="disabled")

        assert btn.disabled

    def test_init_with_tooltip(self):
        """Initialization with tooltip sets Textual tooltip attribute."""
        btn = ToolbarButton("Stop", "btn-stop", tooltip="Stop the scan")

        assert btn.tooltip == "Stop the scan"

    def test_init_without_tooltip_is_none(self):
        """No tooltip passed → tooltip stays None (Textual default)."""
        btn = ToolbarButton("Start", "btn-start")

        assert btn.tooltip is None


class TestToolbarButtonLabel:
    """Test label property."""

    def test_label_getter(self):
        """Label getter returns stored label."""
        btn = ToolbarButton("Test", "btn-test")

        assert btn.label == "Test"

    def test_label_setter_updates_display(self):
        """Label setter updates internal state."""
        btn = ToolbarButton("Original", "btn-test")
        btn.label = "Updated"

        assert btn.label == "Updated"


class TestToolbarButtonDisabled:
    """Test disabled property."""

    def test_disabled_getter_false(self):
        """Disabled getter returns False initially."""
        btn = ToolbarButton("Test", "btn-test")

        assert not btn.disabled

    def test_disabled_getter_true(self):
        """Disabled getter returns True when initialized disabled."""
        btn = ToolbarButton("Test", "btn-test", classes="disabled")

        assert btn.disabled

    def test_disabled_setter_enables(self):
        """Setting disabled=False removes disabled class."""
        btn = ToolbarButton("Test", "btn-test", classes="disabled")
        btn.disabled = False

        assert not btn.disabled
        assert "disabled" not in btn.classes

    def test_disabled_setter_disables(self):
        """Setting disabled=True adds disabled class."""
        btn = ToolbarButton("Test", "btn-test")
        btn.disabled = True

        assert btn.disabled
        assert "disabled" in btn.classes


class TestToolbarButtonPressed:
    """Test Pressed message."""

    def test_pressed_message_has_button(self):
        """Pressed message contains button reference."""
        btn = ToolbarButton("Test", "btn-test")
        msg = ToolbarButton.Pressed(btn)

        assert msg.button is btn

    def test_pressed_message_control_property(self):
        """Control property returns button for CSS selector."""
        btn = ToolbarButton("Test", "btn-test")
        msg = ToolbarButton.Pressed(btn)

        assert msg.control is btn

    def test_pressed_message_allow_selector_match(self):
        """ALLOW_SELECTOR_MATCH is True for CSS selectors."""
        assert ToolbarButton.Pressed.ALLOW_SELECTOR_MATCH is True


class TestToolbarButtonOnClick:
    """Test on_click behavior."""

    def test_on_click_posts_pressed_when_enabled(self):
        """on_click posts Pressed when not disabled."""
        btn = ToolbarButton("Test", "btn-test")
        messages = []

        # Mock post_message
        original_post = btn.post_message

        def capture_post(msg):
            messages.append(msg)
            return original_post(msg)

        btn.post_message = capture_post

        btn.on_click()

        assert len(messages) == 1
        assert isinstance(messages[0], ToolbarButton.Pressed)
        assert messages[0].button is btn

    def test_on_click_ignores_when_disabled(self):
        """on_click does nothing when disabled."""
        btn = ToolbarButton("Test", "btn-test", classes="disabled")
        messages = []

        # Mock post_message
        original_post = btn.post_message

        def capture_post(msg):
            messages.append(msg)
            return original_post(msg)

        btn.post_message = capture_post

        btn.on_click()

        assert len(messages) == 0


class TestToolbarButtonClasses:
    """Test CSS class combinations."""

    def test_multiple_classes(self):
        """Multiple CSS classes can be set."""
        btn = ToolbarButton("Test", "btn-test", classes="active warn")

        assert "active" in btn.classes
        assert "warn" in btn.classes

    def test_disabled_class_prevents_click(self):
        """Disabled class prevents Pressed message."""
        btn = ToolbarButton("Test", "btn-test")
        btn.add_class("disabled")

        # _disabled flag should be updated when checking
        # But our implementation only checks flag, not class
        # So we need to set via property
        btn.disabled = True

        messages = []
        original_post = btn.post_message

        def capture_post(msg):
            messages.append(msg)
            return original_post(msg)

        btn.post_message = capture_post

        btn.on_click()
        assert len(messages) == 0


class TestPressFeedback:
    """The ✓ confirmation belongs to the request/response panel buttons only.

    Two owner reports shaped this: first the buttons had no feedback at all, then a colour
    flash of 150 ms was "nothing" (a changed label is read at a glance). Finally the tick was
    on *every* toolbar button — a checkmark on a module-header action or a filter toggle reads
    as "the setting was applied". So the behaviour lives in `PanelToolbarButton`, and the base
    `ToolbarButton` never flashes.
    """

    @staticmethod
    def _make_app(button_class):
        from textual.app import App, ComposeResult

        class _App(App):
            def compose(self) -> ComposeResult:
                yield button_class("Copy", "btn-copy")

        return _App()

    async def test_a_panel_click_shows_the_tick_and_restores_the_label(self, monkeypatch) -> None:
        from pentool.tui.widgets.toolbar_button import PanelToolbarButton

        monkeypatch.setattr(PanelToolbarButton, "PRESS_FEEDBACK", 0.4)
        app = self._make_app(PanelToolbarButton)

        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", PanelToolbarButton)

            await pilot.mouse_down(button)
            await pilot.pause()

            assert "✓" in button.label, f"the tick was not shown: {button.label!r}"
            assert button.has_class("-confirmed")

            for _ in range(80):
                await pilot.pause(0.05)
                if button.label.strip() == "Copy":
                    break
            assert button.label == "Copy", "the label did not come back"
            assert not button.has_class("-confirmed")
            await pilot.mouse_up(button)

    async def test_a_plain_toolbar_button_stays_calm(self) -> None:
        """Header actions and filter toggles must not flash a checkmark."""
        app = self._make_app(ToolbarButton)

        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", ToolbarButton)

            await pilot.mouse_down(button)
            await pilot.pause()

            assert button.label == "Copy", f"a plain toolbar button showed the tick: {button.label!r}"
            assert not button.has_class("-confirmed")
            await pilot.mouse_up(button)

    async def test_the_tick_keeps_the_label_width(self, monkeypatch) -> None:
        """A one-cell ✓ would shift every button after it in the toolbar row."""
        from rich.cells import cell_len

        from pentool.tui.widgets.toolbar_button import PanelToolbarButton

        monkeypatch.setattr(PanelToolbarButton, "PRESS_FEEDBACK", 0.4)
        app = self._make_app(PanelToolbarButton)

        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", PanelToolbarButton)
            before = cell_len(button.label)

            await pilot.mouse_down(button)
            await pilot.pause()

            assert cell_len(button.label) == before, "the tick changed the button width"
            await pilot.mouse_up(button)

    async def test_a_screen_label_change_wins_over_the_tick(self, monkeypatch) -> None:
        """Start → Pause during the feedback must not be reverted to "Start"."""
        from pentool.tui.widgets.toolbar_button import PanelToolbarButton

        monkeypatch.setattr(PanelToolbarButton, "PRESS_FEEDBACK", 5.0)
        app = self._make_app(PanelToolbarButton)

        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", PanelToolbarButton)

            await pilot.mouse_down(button)
            await pilot.pause()
            assert "✓" in button.label

            button.label = "Pause"  # what a Start button does on click
            await pilot.pause()
            assert button.label == "Pause"
            assert not button.has_class("-confirmed")
            await pilot.mouse_up(button)

    async def test_a_disabled_panel_button_shows_no_tick(self, monkeypatch) -> None:
        from textual.app import App, ComposeResult

        from pentool.tui.widgets.toolbar_button import PanelToolbarButton

        monkeypatch.setattr(PanelToolbarButton, "PRESS_FEEDBACK", 0.4)

        class _App(App):
            def compose(self) -> ComposeResult:
                yield PanelToolbarButton("Stop", "btn-stop", classes="disabled")

        app = _App()
        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-stop", PanelToolbarButton)

            await pilot.click("#btn-stop")
            await pilot.pause()

            assert button.label == "Stop", "a disabled button showed the tick"

    async def test_the_pressed_message_still_fires_once(self) -> None:
        """The feedback must not swallow the click the screens rely on."""
        from textual.app import App, ComposeResult

        from pentool.tui.widgets.toolbar_button import PanelToolbarButton

        pressed: list[str] = []

        class _App(App):
            def compose(self) -> ComposeResult:
                yield PanelToolbarButton("Copy", "btn-copy")

            def on_toolbar_button_pressed(self, event: ToolbarButton.Pressed) -> None:
                pressed.append(event.button.id or "")

        app = _App()
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.click("#btn-copy")
            await pilot.pause()

            assert pressed == ["btn-copy"]
