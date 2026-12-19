"""FileSelectorDialog: Enter in the filename field must confirm the typed name.

Live-run finding (qa-live, develop @ c. v0.6.1): in a directory that has at least
one subdirectory, typing a project name into the "File:" field and pressing Enter
navigates into the highlighted subdirectory instead of creating the project.
``action_confirm`` is never reached, so Ctrl+N cannot create a project on the
default start directory (~) unless that directory happens to be empty.

Root cause: ``FileSelectorDialog.on_key`` handles ``enter`` for the whole dialog
(``FileSelectorDialog`` BINDINGS also bind ``enter`` → ``action_confirm``), checks
only ``table.cursor_row`` and calls ``_navigate_to`` when that row is a directory —
without looking at whether the filename Input has text or focus. Textual's
``Input._on_key`` consumes printable keys but not ``enter``, so the key bubbles up
to the dialog and the typed name is ignored.

These tests describe the behaviour a user expects; they fail on the current code.
"""

from __future__ import annotations

from textual.app import App, ComposeResult
from textual.widgets import Input, Static

from pentool.tui.dialogs.file_selector import FileSelectorDialog, FileSelectorMode


class _Host(App):
    """Minimal host that pushes the dialog and records its result."""

    def __init__(self, start_dir: str) -> None:
        super().__init__()
        self._start_dir = start_dir
        self.results: list = []

    def compose(self) -> ComposeResult:
        yield Static("host", id="host")

    def push(self) -> None:
        self.push_screen(
            FileSelectorDialog(
                mode=FileSelectorMode.SAVE,
                title="New Project — Choose Location",
                start_dir=self._start_dir,
            ),
            self.results.append,
        )


async def test_enter_confirms_the_typed_name_although_a_subdirectory_is_highlighted(tmp_path) -> None:
    """Enter in the "File:" field confirms with that name — it does not descend."""
    (tmp_path / "subdir").mkdir()
    app = _Host(str(tmp_path))
    async with app.run_test(size=(120, 40)) as pilot:
        app.push()
        await pilot.pause()
        dialog = app.screen
        field = dialog.query_one("#filename-input", Input)
        field.focus()
        await pilot.pause()
        field.value = "myproject"
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert app.results == [str(tmp_path / "myproject")], (
            "Enter in the filename field must confirm the typed name, not navigate "
            f"into a directory (dialog stayed on {dialog._current_dir!r})"
        )


async def test_enter_confirms_the_typed_name_even_when_a_file_row_is_highlighted(tmp_path) -> None:
    """A highlighted file row must not hijack Enter either while the name field has text."""
    (tmp_path / "zb_existing.db").write_text("", encoding="utf-8")
    (tmp_path / "aa_dir").mkdir()
    app = _Host(str(tmp_path))
    async with app.run_test(size=(120, 40)) as pilot:
        app.push()
        await pilot.pause()
        dialog = app.screen
        field = dialog.query_one("#filename-input", Input)
        field.focus()
        await pilot.pause()
        field.value = "fresh"
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert app.results == [str(tmp_path / "fresh")], "the typed filename must win over the table cursor"


async def test_enter_in_an_empty_directory_still_confirms(tmp_path) -> None:
    """Counter-check: with no rows at all the same Enter does confirm (the quirk is row-dependent)."""
    app = _Host(str(tmp_path))
    async with app.run_test(size=(120, 40)) as pilot:
        app.push()
        await pilot.pause()
        dialog = app.screen
        field = dialog.query_one("#filename-input", Input)
        field.focus()
        await pilot.pause()
        field.value = "myproject"
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        assert app.results == [str(tmp_path / "myproject")]
