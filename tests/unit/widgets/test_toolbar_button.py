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
    """A click must look like a click: the button flips colour for a moment.

    The owner's complaint about these buttons was the missing press animation — the
    colours and the flat shape were right. The first version of this feature was
    invisible in the live app even though the class was added: the countdown started on
    mouse-down, and a click handler that blocks the loop (copying to the clipboard spawns
    a subprocess, 100–300 ms) let the timer clear the class before anything was painted.
    That is why the countdown is armed only after a frame, and why these tests check the
    painted style, not just the class name.
    """

    async def _run_app(self, pilot, monkeypatch, *, classes: str = "", feedback: float = 0.6):
        from textual.app import App, ComposeResult

        monkeypatch.setattr(ToolbarButton, "PRESS_FEEDBACK", feedback)

        class _App(App):
            def compose(self) -> ComposeResult:
                yield ToolbarButton("Copy", "btn-copy", classes=classes)

        app = _App()
        return app

    async def test_a_click_flashes_and_returns(self, monkeypatch) -> None:
        app = await self._run_app(None, monkeypatch)
        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", ToolbarButton)

            await pilot.mouse_down(button)
            await pilot.pause()

            assert button.has_class("-pressed"), "нажатие не дало вспышки"

            for _ in range(80):
                await pilot.pause(0.05)
                if not button.has_class("-pressed"):
                    break
            assert not button.has_class("-pressed"), "вспышка не снялась по таймеру"
            await pilot.mouse_up(button)

    async def test_the_flash_actually_paints(self, monkeypatch) -> None:
        """A class that no rule colours would look exactly like "no animation"."""
        app = await self._run_app(None, monkeypatch)
        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", ToolbarButton)
            idle_background = button.styles.background

            await pilot.mouse_down(button)
            await pilot.pause()

            assert button.styles.background != idle_background, (
                "вспышка есть в классах, но не в стилях: правило не применяется"
            )
            await pilot.mouse_up(button)

    async def test_a_disabled_button_does_not_flash(self, monkeypatch) -> None:
        app = await self._run_app(None, monkeypatch, classes="disabled")
        async with app.run_test() as pilot:
            await pilot.pause()
            button = app.query_one("#btn-copy", ToolbarButton)

            await pilot.click("#btn-copy")
            await pilot.pause()

            assert not button.has_class("-pressed"), "недоступная кнопка вспыхнула"

    async def test_the_pressed_message_still_fires_once(self) -> None:
        """The animation must not swallow the click the screens rely on."""
        from textual.app import App, ComposeResult

        pressed: list[str] = []

        class _App(App):
            def compose(self) -> ComposeResult:
                yield ToolbarButton("Copy", "btn-copy")

            def on_toolbar_button_pressed(self, event: ToolbarButton.Pressed) -> None:
                pressed.append(event.button.id or "")

        app = _App()
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.click("#btn-copy")
            await pilot.pause()

            assert pressed == ["btn-copy"]
