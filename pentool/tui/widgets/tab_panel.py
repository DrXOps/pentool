"""TabbedContentPanel — a generic tab container with isolation.

Each tab gets its own TabPane with widgets built by build_tab_ui().
The owning module:
1. Defines the TabState dataclass
2. Passes build_tab_ui (builds the TabPane synchronously), save_tab, load_tabs
3. Subscribes to TabActivated / TabDeactivated messages

NB: Internal widget IDs are MEANINGLESS to the screen's @on decorators —
all communication goes through TabbedContentPanel messages.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Awaitable, Callable, Generic, TypeVar

from textual.app import ComposeResult
from textual.css.query import NoMatches
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Input, TabbedContent, TabPane

from pentool.core.logging import get_logger
from pentool.tui.mixins.tab_rename import TabRenameMixin
from pentool.tui.widgets.tab_registry import TabRegistry

logger = get_logger(__name__)


class _SafeTabbedContent(TabbedContent):
    """`TabbedContent` that survives an activation of a tab that no longer exists.

    Textual resolves the active tab in two places (`_on_tabs_tab_activated` and
    `_watch_active`) by querying the `ContentTab` for the new active id. Both raise
    `NoMatches` when that tab was removed in the same message cycle — and Textual 8.2.8
    raises `ValueError("No Tab with id ...")` from `ContentTabs.validate_active` when the
    active id refers to a tab that is no longer in the strip. Both are exactly what a
    project switch or reclaiming an example tab does: the panel closes its tabs (Intruder
    on mount, a restored project, `close_all`, `claim_or_create`) and creates a new one
    while the activation message for the old id is still queued. The exception escapes
    Textual's own message handler, so Textual treats it as fatal and takes the whole TUI
    down:

        FATAL EXCEPTION: No nodes match '#--content-tab-intruder-tab-1' on ContentTabs()

    Losing one activation is harmless — the panel re-activates itself on the next frame —
    losing the app is not. Both overrides log the stale id and let the panel continue; the
    panel's own `_set_active` already retries while the `ContentTab` is not mounted.
    """

    def _on_tabs_tab_activated(self, event) -> None:  # type: ignore[override]
        # Textual's MRO dispatch calls every `_on_tabs_tab_activated` in the hierarchy,
        # including `TabbedContent`'s own: stop the default action here so the base
        # handler does not run a second time after we already delegated to it.
        event.prevent_default()
        try:
            super()._on_tabs_tab_activated(event)
        except (NoMatches, ValueError):
            logger.debug(
                "tab panel: stale activation for %r ignored",
                getattr(getattr(event, "tab", None), "id", "?"),
            )

    def _watch_active(self, active: str) -> None:
        try:
            super()._watch_active(active)
        except (NoMatches, ValueError):
            logger.debug("tab panel: active %r has no ContentTab yet", active)


# ── Hooks (optional) ─────────────────────────────────────────────────
# A module may pass a callable that is invoked on specific events.
# For example, on tab creation — persist it to the DB.
# They are optional: the module can subscribe to messages instead.


@dataclass
class _TabMeta:
    """Internal state of a tab inside the container."""

    tab_id: str
    pane: TabPane
    name: str


TState = TypeVar("TState")


class TabbedContentPanel(TabRenameMixin, Widget, Generic[TState]):
    """Generic container with isolated tabs.

    Generic[TState] — the module passes in its own dataclass (e.g. _IntruderTabState).

    Args:
        id: container ID in the DOM (needed for @on filtering).
        tab_id_prefix: prefix for generated tab_id (e.g. "intruder-tab-").
        content_id: id of the inner `TabbedContent`; defaults to ``f"{id}-content"``.
            A screen that keeps talking to the `TabbedContent` by its historical id
            passes that id here.
        build_tab_ui: (state, tab_id) -> TabPane. Builds the widgets synchronously.
        save_tab: (state) -> Awaitable. Persist the tab state.
        load_tabs: () -> Awaitable[list[state]]. Load all tabs.
        rename_tab: (state) -> None. Called after a tab was renamed, so the owner can
            persist the new name.
        registry: the tab bookkeeping to use. A screen that already owns a `TabRegistry`
            passes it here, so "which tabs exist / which is active" has one owner
            instead of two copies.
    """

    # ── Messages ───────────────────────────────────────────────────────
    # All messages take the owner (the TabbedContentPanel itself) and expose it
    # via `control`. This is required by @on(TabActivated, "#intruder-tabs"):
    # the decorator matches the CSS selector against message.control, so control
    # must return the panel widget itself (following Textual's TabbedContent).

    class TabCreated(Message):
        """Posted AFTER a tab is created."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, owner: "TabbedContentPanel", tab_id: str, tab_state: object) -> None:
            self.tab_id = tab_id
            self.tab_state = tab_state
            super().__init__()
            self._owner = owner

        @property
        def control(self) -> "TabbedContentPanel":
            return self._owner

    class TabActivated(Message):
        """Posted AFTER switching to a new tab."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, owner: "TabbedContentPanel", tab_id: str, tab_state: object) -> None:
            self.tab_id = tab_id
            self.tab_state = tab_state
            super().__init__()
            self._owner = owner

        @property
        def control(self) -> "TabbedContentPanel":
            return self._owner

    class TabDeactivated(Message):
        """Posted BEFORE switching to another tab (the old one is still active)."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, owner: "TabbedContentPanel", tab_id: str, tab_state: object) -> None:
            self.tab_id = tab_id
            self.tab_state = tab_state
            super().__init__()
            self._owner = owner

        @property
        def control(self) -> "TabbedContentPanel":
            return self._owner

    class TabClosed(Message):
        """Posted AFTER a tab is closed."""

        ALLOW_SELECTOR_MATCH = True

        def __init__(self, owner: "TabbedContentPanel", tab_id: str, tab_state: object) -> None:
            self.tab_id = tab_id
            self.tab_state = tab_state
            super().__init__()
            self._owner = owner

        @property
        def control(self) -> "TabbedContentPanel":
            return self._owner

    # ── Configuration ────────────────────────────────────────────────────

    def __init__(
        self,
        *,
        id: str = "tcp",
        tab_id_prefix: str = "tcp-tab-",
        content_id: str | None = None,
        build_tab_ui: Callable[[TState, str], TabPane] | None = None,
        mount_tab_ui: Callable[[TState, str], None] | None = None,
        save_tab: Callable[[TState], Awaitable[None]] | None = None,
        load_tabs: Callable[[], Awaitable[list[TState]]] | None = None,
        rename_input_id: str = "tcp-rename-input",
        rename_tab: Callable[[TState], None] | None = None,
        registry: TabRegistry[TState] | None = None,
        # Minimum number of tabs (1 = the last one cannot be closed)
        min_tabs: int = 1,
    ) -> None:
        super().__init__(id=id)
        self._content_id = content_id or f"{id}-content"
        self._tab_id_prefix = tab_id_prefix
        self._build_tab_ui = build_tab_ui
        self._mount_tab_ui = mount_tab_ui
        self._save_tab = save_tab
        self._load_tabs_fn = load_tabs
        self._rename_input_id = rename_input_id
        self._rename_tab = rename_tab
        self._min_tabs = min_tabs
        #: Screen-specific test for "this tab is still the untouched example one";
        #: None means no tab is ever reclaimed.
        self._pristine_predicate = None

        # ── State ──────────────────────────────────────────────────────
        # Tab bookkeeping lives in `TabRegistry` (step 11): the panel keeps the panes
        # (`_meta`) and the counter, the registry keeps the states and the active id.
        # A screen may pass its registry so both read the same object.
        self._registry: TabRegistry[TState] = registry if registry is not None else TabRegistry()
        self._meta: dict[str, _TabMeta] = {}  # tab_id → meta
        self._counter: int = 0
        self._generation: int = 0

        # ── Generation guard ────────────────────────────────────────────
        # Protects against stale callbacks when the project changes.
        # The screen calls set_generation_guard() before load_tabs_from_storage().
        self._tabs_generation: int = 0

    # ── compose ──────────────────────────────────────────────────────────

    def compose(self) -> ComposeResult:
        yield _SafeTabbedContent(id=self._content_id)
        # Class in addition to id: screens style the field with a single `.tab-rename`
        # rule instead of a copy of that rule per screen with its own id.
        inp_rename = Input(id=self._rename_input_id, classes="tab-rename", placeholder="Tab name...", compact=True)
        inp_rename.display = False
        yield inp_rename

    # ── Properties ──────────────────────────────────────────────────────

    @property
    def tabs_content(self) -> TabbedContent:
        return self.query_one(f"#{self._content_id}", TabbedContent)

    @property
    def active_tab_id(self) -> str | None:
        return self._registry.active_id

    @property
    def active_state(self) -> TState | None:
        return self._registry.active

    @property
    def tab_count(self) -> int:
        return len(self._registry)

    @property
    def min_tabs(self) -> int:
        """Minimum number of tabs the panel keeps open (constructor value)."""
        return self._min_tabs

    @property
    def can_close_tab(self) -> bool:
        """True when action_close_tab() would actually close the active tab."""
        return len(self._registry) > self._min_tabs

    @property
    def all_states(self) -> list[TState]:
        return self._registry.states

    # ── Generation guard ──────────────────────────────────────────────────

    def set_generation(self, gen: int) -> None:
        """Set the generation used for stale protection on project change."""
        self._tabs_generation = gen

    def _is_stale(self) -> bool:
        """Check whether the generation changed (stale callback)."""
        return self._tabs_generation == 0  # simplified; screen sets it

    # ── Lifecycle: create / close / switch ───────────────────────────────

    def action_new_tab(self, *, state: TState | None = None, name: str | None = None) -> str:
        """Create a new tab.

        Args:
            state: prebuilt TabState (from load_tabs or default).
            name: tab name (ignored when state is passed).

        Returns:
            tab_id.
        """
        # Creating a tab makes it active just like switching does, but
        # TabDeactivated never arrives on this path: ``tc.active = tab_id``
        # is set before the pane is in the DOM, so Textual does not post
        # TabActivated for this panel at all (verified: the
        # on_tabbed_content_tab_activated handler is never called), which means
        # the "deactivate the old one" branch never fires either. The owner never
        # learns that the previous tab stopped being active — and everything it
        # kept "per tab" outside of state (the global Intruder toolbar:
        # Threads/Delay) stays unsaved. Hence we post it ourselves while
        # the registry still points at the old tab.
        previous_id = self._registry.active_id
        if previous_id and previous_id in self._registry:
            previous_state = self._registry.get(previous_id)
            if previous_state is not None:
                self.post_message(self.TabDeactivated(self, previous_id, previous_state))

        self._counter += 1
        tab_id = f"{self._tab_id_prefix}{self._counter}"
        if state is None:
            name = name or f"Tab {self._counter}"
            import uuid

            state = self._make_default_state(tab_id, name)
            state.tab_id = tab_id
            if hasattr(state, "tab_uid"):
                state.tab_uid = uuid.uuid4().hex
            if hasattr(state, "name"):
                state.name = name
        elif hasattr(state, "tab_id"):
            # A caller-supplied state comes from persistence and either has no
            # tab_id or one from a previous run. The per-tab widget ids are
            # built from ``state.tab_id`` by the owner (``_wid(tab_id, …)``), so
            # leaving it stale means the tab body mounts under a different id
            # than the one every lookup uses — the pane stays an empty
            # placeholder forever. ``tab_uid`` is the persistence key and is
            # deliberately left alone.
            state.tab_id = tab_id

        # Step 1: build the TabPane (children via *args get mounted when added).
        pane_id = getattr(state, "name", f"Tab {self._counter}")
        if self._build_tab_ui is not None:
            pane = self._build_tab_ui(state, tab_id)
            if pane is None:
                pane = TabPane(pane_id, id=tab_id)
        else:
            pane = TabPane(pane_id, id=tab_id)
        # `activate=False`: the tab becomes active only once the pane is in the DOM
        # (the owner is told by TabActivated, as before).
        self._registry.add(tab_id, state, activate=False)
        meta = _TabMeta(tab_id=tab_id, pane=pane, name=pane_id)
        self._meta[tab_id] = meta

        try:
            tc = self.tabs_content
            # Two separate hazards, both fatal for the whole app (`NoMatches`
            # inside Textual's own callback):
            #  * `add_pane()` asks the inner `Tabs` for `#tabs-list`, which on a
            #    lazily mounted screen may not exist yet;
            #  * setting `tc.active` right after `add_pane()` makes Textual look
            #    up the ContentTab for that id before the pane's tab is mounted.
            #    Add when the strip is ready, then activate on the next frame.
            if tc.query("#tabs-list"):
                added = tc.add_pane(pane)
                # Activate only after `add_pane` completed: Textual activates the first tab of
                # a fresh Tabs instance itself when its mount finishes, and that activation can
                # land *after* this method. Assigning `active` earlier made a second tab lose
                # the focus again a frame later (the user saw an empty new tab).
                self._activate_after_add(tc, added, tab_id)
            else:
                self._defer_add_pane(tc, pane, tab_id)
        except Exception:
            # The new tab is in the registry, but its pane is not in the DOM:
            # switching to it will show an empty body and the tab cannot be closed.
            logger.exception("action_new_tab setup failed for %s", tab_id)

        self._registry.activate(tab_id)

        # Build per-tab UI and notify the owner once the widget is in the DOM.
        self.call_after_refresh(self._post_tab_messages, tab_id, state)
        return tab_id

    def _set_active(self, tc: TabbedContent, tab_id: str, attempts: int = 20) -> None:
        """Assign ``TabbedContent.active`` without racing the pane mount.

        Textual raises ``NoMatches`` when it resolves the active id before the pane's
        ``ContentTab`` is mounted (``add_pane`` mounts it one pass later) and ``NoMatches``
        again from its own message handler, which is fatal for the app. So the id is only
        assigned once the ``ContentTab`` actually exists (``get_tab`` is the public lookup);
        until then the assignment is retried on the next frame, as long as the tab lives.
        """
        if tab_id not in self._registry:
            return  # closed meanwhile
        try:
            tc.get_tab(tab_id)
        except (NoMatches, ValueError):
            if attempts > 0:
                self.call_after_refresh(lambda: self._set_active(tc, tab_id, attempts - 1))
            else:
                logger.warning("tab panel: tab %s has no ContentTab after retries", tab_id)
            return

        try:
            tc.active = tab_id
            return
        except (NoMatches, ValueError) as exc:
            logger.debug("tab panel: active %s postponed: %s", tab_id, exc)
        if attempts > 0:
            self.call_after_refresh(lambda: self._set_active(tc, tab_id, attempts - 1))
        else:
            logger.warning("tab panel: tab %s never became active", tab_id)

    def _activate_after_add(self, tc: TabbedContent, added: object, tab_id: str) -> None:
        """Wait for `add_pane` to finish, then activate the tab."""
        try:
            # Probe for an app first: `run_worker` without one silently drops the coroutine
            # ("never awaited"), and unit tests build the panel from its constructor.
            self.app  # noqa: B018 - the property raises when the widget is not mounted
        except Exception as exc:
            logger.debug("tab panel: no app attached (%s), activating now", exc, exc_info=True)
            self._set_active(tc, tab_id)
            return
        self.run_worker(
            self._await_add_and_activate(tc, added, tab_id),
            exclusive=False,
            name=f"tab-add-{tab_id}",
        )

    async def _await_add_and_activate(self, tc: TabbedContent, added: object, tab_id: str) -> None:
        try:
            await added  # type: ignore[misc] - AwaitComplete from Textual
        except Exception:
            logger.warning("tab panel: pane %s not added", tab_id, exc_info=True)
        if tab_id not in self._registry:
            return
        if self._registry.active_id != tab_id:
            # Another tab was activated while this pane was being added (a click, a
            # programmatic switch, the neighbour rule): that request is newer, and pulling
            # the focus back to this tab would undo it.
            return
        self._set_active(tc, tab_id)

    def _reinforce_active(self, tc: TabbedContent, tab_id: str) -> None:
        """Keep the tab the panel asked for when a queued activation of an older tab lands."""
        if tab_id not in self._registry:
            return
        if self._registry.active_id != tab_id:
            # Another tab was activated in the meantime (a click, a programmatic switch, the
            # neighbour rule after a close): that activation is newer than this request.
            return
        if tc.active == tab_id:
            return
        try:
            tc.get_tab(tab_id)
        except (NoMatches, ValueError):
            return  # the ContentTab is gone: nothing to show for this id
        try:
            tc.active = tab_id
        except (NoMatches, ValueError) as exc:
            logger.debug("tab panel: reinforce of %s failed: %s", tab_id, exc)

    def _defer_add_pane(self, tc: TabbedContent, pane: TabPane, tab_id: str, attempts: int = 5) -> None:
        """Retry `add_pane` on the next frame until the tab strip exists.

        `TabbedContent.add_pane()` asks the inner `Tabs` for `#tabs-list`, which
        is mounted one pass after the panel itself. On a lazily mounted screen the
        first tab can be created earlier than that, and Textual raised
        `NoMatches` as a fatal exception — the whole TUI went down.
        """

        def attempt() -> None:
            if tab_id not in self._registry:
                return  # closed meanwhile
            if not tc.query("#tabs-list"):
                if attempts > 0:
                    self.call_after_refresh(lambda: self._defer_add_pane(tc, pane, tab_id, attempts=attempts - 1))
                else:
                    logger.error("tab panel: #tabs-list never appeared for %s", tab_id)
                return
            try:
                added = tc.add_pane(pane)
            except Exception:
                logger.exception("action_new_tab setup failed for %s", tab_id)
                return
            self._activate_after_add(tc, added, tab_id)

        self.call_after_refresh(attempt)

    def _post_tab_messages(self, tab_id: str, state: TState) -> None:
        """Post messages after widget is ready."""
        # If the pane was built via build_tab_ui (with children) — no mount needed.
        # Otherwise we finish building it through _mount_tab_ui.
        self._do_build_ui(tab_id, state)
        # Post the messages meant for the screen
        self.post_message(self.TabCreated(self, tab_id, state))
        self.post_message(self.TabActivated(self, tab_id, state))

    def _do_build_ui(self, tab_id: str, state: TState) -> None:
        """Mount the per-tab widgets into the TabPane (the TabPane is already in the DOM)."""
        if tab_id not in self._registry:
            return
        # If the pane was already built with children via build_tab_ui — nothing to do.
        existing = self._meta[tab_id].pane if tab_id in self._meta else None
        if existing is not None and list(existing.children):
            return
        if self._mount_tab_ui:
            self._mount_tab_ui(state, tab_id)

    def _make_default_state(self, tab_id: str, name: str) -> TState:
        """Create an empty TabState (when the module did not supply one)."""
        if hasattr(self, "_default_state_factory") and self._default_state_factory is not None:
            return self._default_state_factory(tab_id, name)

        @dataclass
        class _DummyState:
            tab_id: str = ""
            name: str = ""
            template_text: str = ""

        return _DummyState(tab_id=tab_id, name=name)  # type: ignore[return-value]

    def set_default_state_factory(self, factory):
        """Set the factory used to create the default TabState."""
        self._default_state_factory = factory

    def set_pristine_predicate(self, predicate) -> None:
        """Teach the panel which tab is still the untouched "example" one.

        Each screen knows its own state shape, so the rule lives with the screen; the panel
        only needs a yes/no answer. Without a predicate nothing is ever reclaimed.
        """
        self._pristine_predicate = predicate

    def claim_or_create(self, create: Callable[[], str]) -> str:
        """Create a tab through *create*, first dropping the untouched example tab.

        The screens build a tab in their own way (a name, a pending request, a restored
        uid), so the panel only owns the decision *whether* the old tab should go.
        """
        pristine = self._pristine_tab_id()
        if pristine is not None:
            logger.debug("tab_panel: reclaiming the untouched example tab %s", pristine)
            self.close_tab(pristine)
        tab_id = create()
        if tab_id:
            self.switch_to(tab_id)
        return tab_id

    def claim_tab(self, state: TState) -> str:
        """The tab a request sent from another module belongs to.

        When the only tab is still the untouched example one, it is the scaffolding the
        module opened with — the request takes its place instead of landing in a second,
        inactive tab (owner report 2026-12-02: the request opened in a second tab while the
        example tab stayed active). Otherwise a normal new tab is created.

        Closing happens *before* the new tab exists so the user never sees an empty second
        tab; the incoming state is mounted into the new one and becomes active.
        """
        pristine = self._pristine_tab_id()
        if pristine is not None:
            logger.debug("tab_panel: reclaiming the untouched example tab %s", pristine)
            self.close_tab(pristine)
        tab_id = self.action_new_tab(state=state)
        self.switch_to(tab_id)
        return tab_id

    def _pristine_tab_id(self) -> str | None:
        """The single untouched tab, or None (no predicate, several tabs, or edited)."""
        predicate = getattr(self, "_pristine_predicate", None)
        if predicate is None or len(self._registry) != 1:
            return None
        tab_id = self._registry.active_id
        if tab_id is None:
            return None
        state = self._registry.get(tab_id)
        if state is None:
            return None
        try:
            return tab_id if predicate(state) else None
        except Exception:  # noqa: BLE001 — a broken predicate must not lose the request
            logger.warning("tab_panel: pristine predicate failed", exc_info=True)
            return None

    def close_tab(self, tab_id: str) -> bool:
        """Close *tab_id* (the caller has already decided it should go)."""
        if tab_id not in self._registry.ids:
            return False
        state = self._registry.get(tab_id)
        try:
            self.tabs_content.remove_pane(tab_id)
        except Exception as exc:  # noqa: BLE001 — the pane may already be gone
            logger.debug("tab_panel: pane %s not removed: %s", tab_id, exc)
        self._registry.close(tab_id)
        self._meta.pop(tab_id, None)
        remaining = self._registry.active_id
        if remaining is not None:
            try:
                self._set_active(self.tabs_content, remaining)
            except Exception as exc:  # noqa: BLE001 — teardown
                logger.debug("tab_panel: cannot switch to %s: %s", remaining, exc)
        if state is not None:
            self.post_message(self.TabClosed(self, tab_id, state))
        return True

    def action_close_tab(self) -> None:
        """Close the active tab (when > min_tabs)."""
        if len(self._registry) <= self._min_tabs:
            return
        tab_id = self._registry.active_id
        if tab_id is None:
            return
        state = self._registry.get(tab_id)
        try:
            tc = self.tabs_content
            tc.remove_pane(tab_id)
        except NoMatches as exc:
            # The pane stays in the DOM even though it was already removed from
            # the registry just below — the tab is visible but cannot be switched to.
            # `NoMatches` — the tab container is not in the tree (screen teardown).
            logger.debug("tab_panel: pane %s not removed: %s", tab_id, exc)
        # The registry hands the active id to the left neighbour by itself.
        self._registry.close(tab_id)
        self._meta.pop(tab_id, None)
        # Switch to the last remaining tab
        new_id = self._registry.active_id
        if new_id is not None:
            try:
                tc = self.tabs_content
            except NoMatches as exc:
                # The container is not in the tree (screen leaving).
                logger.debug("tab_panel: container gone, cannot switch to %s: %s", new_id, exc)
            else:
                self._set_active(tc, new_id)
        if state is not None:
            self.post_message(self.TabClosed(self, tab_id, state))

    def switch_to(self, tab_id: str) -> None:
        """Switch to a tab by id programmatically."""
        if tab_id not in self._registry:
            return
        # Deactivate old
        old_id = self._registry.active_id
        if old_id and old_id in self._registry and old_id != tab_id:
            old_state = self._registry.get(old_id)
            if old_state is not None:
                self.post_message(self.TabDeactivated(self, old_id, old_state))
        # Activate new
        self._registry.activate(tab_id)
        try:
            tc = self.tabs_content
        except NoMatches as exc:
            # The state considers the tab active while the screen shows the previous
            # one — edits will go to the wrong place.
            logger.debug("tab_panel: switch to %s not shown: %s", tab_id, exc)
        else:
            self._set_active(tc, tab_id)
        state = self._registry.get(tab_id)
        if state is not None:
            self.post_message(self.TabActivated(self, tab_id, state))

    def get_any_tab_id(self) -> str | None:
        """Return any tab_id (for tests)."""
        ids = self._registry.ids
        return ids[0] if ids else None

    async def close_all(self, *, post_closed: bool = True) -> None:
        """Close all tabs (on project change).

        IMPORTANT: every remove_pane() is awaited. Previously the discard-style
        approach meant: reload_from_project calls close_all() and then
        action_new_tab() right away, and if the pane with the same id is still
        being removed from the DOM, the new add_pane with the old id failed (id
        already taken) → the header was not added, and subsequent "+" clicks drifted.
        As in Repeater: await remove_pane() — to avoid a race with action_new_tab().

        ``post_closed=False`` — the tabs are dropped without the `TabClosed` messages.
        A screen that keeps the states elsewhere (project switch) uses it when closing
        means "forget the DOM", not "the user deleted these tabs".
        """
        for tab_id in self._registry.ids:
            state = self._registry.get(tab_id)
            try:
                tc = self.tabs_content
                await tc.remove_pane(tab_id)
            except Exception as exc:
                # This is exactly the race described in the docstring above: a pane
                # that was not removed with the same id breaks the next add_pane.
                logger.debug("tab_panel: pane %s not removed in close_all: %s", tab_id, exc)
            if state is not None and post_closed:
                self.post_message(self.TabClosed(self, tab_id, state))
        self._registry.replace_all([])
        self._meta.clear()
        self._counter = 0

    async def load_from_storage(self) -> None:
        """Load tabs from storage (via load_tabs)."""
        if self._load_tabs_fn is None:
            return
        try:
            states = await self._load_tabs_fn()
        except Exception:
            # The tabs did not come back from storage — the panel stays empty even
            # though the data is in the DB. Silence here = "the tabs are gone".
            logger.warning("tab_panel: tabs not loaded from storage", exc_info=True)
            return
        if not states:
            return
        for st in states:
            tab_id = getattr(st, "tab_id", "")
            if not tab_id:
                continue
            # Avoid duplicates
            existing_tab_id = self._find_by_tab_uid(st)
            if existing_tab_id:
                continue
            self.action_new_tab(state=st)

    def _find_by_tab_uid(self, state: TState) -> str | None:
        """Find a tab by tab_uid (so that no duplicate is created)."""
        uid = getattr(state, "tab_uid", None)
        if not uid:
            return None
        for tid in self._registry.ids:
            if getattr(self._registry.get(tid), "tab_uid", None) == uid:
                return tid
        return None

    # ── Rename (double-click) ───────────────────────────────────────────

    # Rename (double-click / F2) comes from TabRenameMixin: the same four handlers lived
    # here and in BaseModuleScreen, and a third time in RepeaterScreen.
    def _rename_state(self, tab_id: str) -> object | None:
        """A tab of this panel, if it has state (the mixin uses it for name + ownership)."""
        return self._registry.get(tab_id)

    def _apply_tab_rename(self, tab_id: str, new_name: str) -> None:
        state = self._registry.rename(tab_id, new_name)
        if state is None:
            return
        self._update_tab_label(tab_id, new_name)
        if self._rename_tab is not None:
            # The owner persists the name (Repeater: upsert into `repeater_tabs`).
            self._rename_tab(state)

    def _update_tab_label(self, tab_id: str, name: str) -> None:
        try:
            tc = self.tabs_content
            tab_widget = tc.get_tab(tab_id)
            if tab_widget is not None:
                tab_widget.label = name
        except Exception as exc:
            # The name changed in the state but the header still shows the old one:
            # the rename looks like it was never applied.
            logger.debug("tab_panel: label not updated for %s: %s", tab_id, exc)

    def update_tab_label(self, tab_id: str, label: str) -> None:
        """Public method to update the label (e.g. with a * dirty marker)."""
        self._update_tab_label(tab_id, label)

    # ── TabActivated (from Textual) ─────────────────────────────────────

    def on_tabbed_content_tab_activated(self, event: TabbedContent.TabActivated) -> None:
        if event.tabbed_content.id != self._content_id:
            return
        pane = event.pane
        if pane is None or pane.id is None:
            return
        new_tab_id = pane.id
        if new_tab_id not in self._registry:
            return  # a pane whose state is gone (screen teardown)

        # Deactivate old
        old_id = self._registry.active_id
        if old_id and old_id in self._registry and old_id != new_tab_id:
            old_state = self._registry.get(old_id)
            if old_state is not None:
                self.post_message(self.TabDeactivated(self, old_id, old_state))

        # Activate new
        self._registry.activate(new_tab_id)
        new_state = self._registry.get(new_tab_id)
        if new_state is not None:
            self.post_message(self.TabActivated(self, new_tab_id, new_state))

    # ── Get state ───────────────────────────────────────────────────────

    def get_state(self, tab_id: str) -> TState | None:
        return self._registry.get(tab_id)

    def get_tab_id_by_uid(self, tab_uid: str) -> str | None:
        """Find the tab_id by tab_uid (for DB loading)."""
        for tid in self._registry.ids:
            if getattr(self._registry.get(tid), "tab_uid", None) == tab_uid:
                return tid
        return None
