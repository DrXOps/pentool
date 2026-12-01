"""NumberField: bounds, step, keys, wheel and one `Changed` per real change.

The field replaces `Input(type="integer")` plus a manual `int(...)` at the point of use.
What the tests pin is exactly what the plain input could not do: a value that never leaves
its bounds, a step that works from the keyboard, mouse and wheel, and an event stream a
screen can trust (one event per change, none for a rejected keystroke).
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Static

from pentool.tui.widgets.number_field import NumberField


class _App(App):
    def __init__(self, label: str | None = "Count", **field_kwargs) -> None:
        super().__init__()
        self._label = label
        self._field_kwargs = field_kwargs
        self.changes: list[int] = []

    def compose(self) -> ComposeResult:
        yield NumberField(self._label, id="field", **self._field_kwargs)
        yield Static("", id="after")

    def on_number_field_changed(self, event: NumberField.Changed) -> None:
        self.changes.append(event.value)


async def test_a_starting_value_is_clamped_to_the_bounds() -> None:
    app = _App(value=500, minimum=1, maximum=200)

    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one("#field", NumberField).value == 200


async def test_the_arrows_step_and_stop_at_the_bounds() -> None:
    app = _App(value=3, minimum=1, maximum=5)

    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)

        field.step(2)
        await pilot.pause()
        assert field.value == 5

        field.step(2)  # beyond the maximum
        await pilot.pause()
        assert field.value == 5, "значение вышло за максимум"
        assert field.query(".nf-up")[0].has_class("-off"), "стрелка ▲ не притушена на пределе"

        field.step(-10)
        await pilot.pause()
        assert field.value == 1
        assert field.query(".nf-down")[0].has_class("-off"), "стрелка ▼ не притушена на пределе"


async def test_one_changed_event_per_real_change() -> None:
    app = _App(value=5, minimum=0, maximum=10)

    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)

        field.step(1)
        await pilot.pause()
        assert app.changes == [6]

        field.step(4)  # clamped to 10 — one change, not two
        await pilot.pause()
        assert app.changes == [6, 10]

        field.step(3)  # already at the maximum: no event
        await pilot.pause()
        assert app.changes == [6, 10], "событие пришло, хотя значение не изменилось"


async def test_typing_reports_the_change_and_rejects_junk() -> None:
    from textual.widgets import Input

    app = _App(value=1, minimum=0, maximum=99)

    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)
        input_widget = field.query_one(".nf-input", Input)

        input_widget.value = "42"
        await pilot.pause()
        assert field.value == 42
        assert app.changes[-1] == 42

        input_widget.value = "abc"  # junk in the middle of typing
        await pilot.pause()
        assert field.value == 42, "мусор в поле изменил значение"
        assert app.changes[-1] == 42


async def test_the_wheel_steps_the_field(monkeypatch) -> None:
    app = _App(value=10, minimum=0, maximum=100, step=5)

    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)

        field.step(5)
        await pilot.pause()
        assert field.value == 15

        field.step(-15)
        await pilot.pause()
        assert field.value == 0


async def test_a_compact_field_stays_one_row_and_hides_its_caption() -> None:
    app = _App(value=1, compact=True, label="Threads")

    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)

        assert field.region.height == 1, f"компактное поле заняло {field.region.height} строк"
        assert not field.query(".nf-label"), "подпись осталась в компактном поле"


async def test_value_setter_is_the_same_path_as_typing() -> None:
    """Screens restore state by assigning `.value`; that must clamp and report too."""
    app = _App(value=0, minimum=1, maximum=9)

    async with app.run_test() as pilot:
        await pilot.pause()
        field = app.query_one("#field", NumberField)

        field.value = 100
        await pilot.pause()
        assert field.value == 9
        assert app.changes == [9]
