"""Declarative settings fields: one spec per setting instead of one handler per setting.

Every settings pane collected its fields by hand: a `query_one`, a try/except that logged a
warning and carried on, an `isdigit()` check, a clamp (`max(1, …)`) and a comparison with the
current config value — four times over, with slightly different rules each time (the network
pane clamps `max_redirects` at 0 but the project pane clamps the interval at 1; a missing field
is a warning in one pane and a silent skip in another).

A `FieldSpec` says once what the field is: which config key it writes, which widget id holds it,
how to read it, and the one clamp that applies. `collect_changes()` then does the loop for the
whole section and returns only the keys whose value actually changed — the shape
`SettingsScreen._save_settings()` expects.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, Literal

from textual.containers import Horizontal
from textual.css.query import NoMatches
from textual.widgets import Input, Static

from pentool.core.logging import get_logger
from pentool.tui.widgets.nice_checkbox import NiceCheckbox as Checkbox
from pentool.tui.widgets.paste_button import PasteButton

logger = get_logger(__name__)

FieldKind = Literal["bool", "int", "text", "option"]


@dataclass(frozen=True)
class FieldSpec:
    """One setting: config key, widget id, how to read it, how to validate it."""

    key: str
    widget_id: str
    #: "bool" for a Checkbox, "int"/"text" for an Input, "option" for an OptionCycler.
    kind: FieldKind
    #: Row label in the pane ("Listen port:"); empty means the row has no label.
    label: str = ""
    minimum: int | None = None
    maximum: int | None = None
    #: For text fields: an empty input means "leave as is" (host, user agent, header name).
    require_text: bool = False
    #: Text inside a checkbox when it differs from the row label.
    widget_label: str = ""
    placeholder: str = ""
    #: Render a paste button next to the input: the value is typed by pasting
    #: (header name/value, licence key are copied from tickets and e-mails).
    paste: bool = False
    #: `(label, value)` pairs for an `option` field (an OptionCycler).
    choices: tuple[tuple[str, str], ...] = ()

    def coerce(self, raw: Any) -> tuple[Any, str | None]:
        """Return `(value, error)` for the raw widget value; error means "skip this field"."""
        if self.kind == "bool":
            return bool(raw), None
        text = str(raw).strip()
        if self.kind == "int":
            if not text.isdigit():
                return None, f"{self.key}: not a number"
            value = int(text)
            if self.minimum is not None:
                value = max(self.minimum, value)
            if self.maximum is not None:
                value = min(self.maximum, value)
            return value, None
        if self.require_text and not text:
            return None, f"{self.key}: empty"
        return text, None


@dataclass(frozen=True)
class SectionSpec:
    """A pane's worth of fields."""

    name: str
    fields: tuple[FieldSpec, ...]


def render_field(spec: FieldSpec, cfg: Any) -> Any:
    """The input widget for a spec, prefilled from *cfg*."""
    current = getattr(cfg, spec.key, None)
    if spec.kind == "bool":
        return Checkbox(spec.widget_label or spec.label, value=bool(current), id=spec.widget_id)
    if spec.kind == "option":
        from pentool.tui.widgets.option_cycler import OptionCycler

        return OptionCycler(list(spec.choices), initial=str(current or ""), id=spec.widget_id)
    if spec.kind == "int":
        # A number with bounds is a `NumberField`: it owns the range (`minimum`/`maximum`)
        # instead of a `coerce()` that silently rewrites what the user typed, and it can be
        # stepped with ↑/↓, PgUp/PgDn and the wheel.
        from pentool.tui.widgets.number_field import NumberField

        return NumberField(
            value=int(current or 0),
            minimum=spec.minimum,
            maximum=spec.maximum,
            compact=True,
            id=spec.widget_id,
        )
    field = Input(
        value="" if current is None else str(current),
        id=spec.widget_id,
        placeholder=spec.placeholder,
        compact=True,
    )
    if not spec.paste:
        return field
    # A row with a paste button: the input keeps its id, the button knows where to paste.
    return Horizontal(field, PasteButton(spec.widget_id), classes="paste-row")


def render_rows(fields: Iterable[FieldSpec], cfg: Any) -> Iterator[Any]:
    """The pane rows for *fields*: one label + widget per row, in a `row` container."""
    for spec in fields:
        with Horizontal(classes="row"):
            if spec.label:
                yield Static(f"{spec.label}:", classes="row-label")
            yield render_field(spec, cfg)


def apply_section(screen: Any, section: SectionSpec, cfg: Any) -> list[str]:
    """Prefill a section's widgets from *cfg*; return the ids that could not be set.

    The screen used to prefill by hand and by *assumed* widget type, which is how a field
    turned into a `NumberField` (or a `NiceCheckbox`) while the prefill still asked for
    `Input`/`Checkbox`: `WrongType` aborted the whole block and every field after it kept
    the previous project's value. Here the type comes from the same spec that renders the
    widget, so the two cannot disagree.
    """
    missing: list[str] = []
    for spec in section.fields:
        try:
            widget = screen.query_one(f"#{spec.widget_id}")
        except NoMatches:
            missing.append(spec.widget_id)
            continue
        current = getattr(cfg, spec.key, None)
        try:
            if spec.kind == "bool":
                widget.value = bool(current)
            elif spec.kind == "int":
                widget.value = int(current or 0)
            elif spec.kind == "option":
                # OptionCycler.value is read-only by design: the widget picks an option
                # by its API, and assigning raised AttributeError that the prefill then
                # reported as "field not prefilled".
                widget.set_value(str(current or ""))
            else:
                widget.value = "" if current is None else str(current)
        except Exception:  # noqa: BLE001 — one bad field must not blank the rest
            logger.warning("settings: %s not prefilled", spec.widget_id, exc_info=True)
            missing.append(spec.widget_id)
    return missing


def _read_widget(screen: Any, spec: FieldSpec) -> Any:
    widget = screen.query_one(f"#{spec.widget_id}")
    if isinstance(widget, Checkbox):
        return widget.value
    return widget.value  # Input and OptionCycler both expose `.value`


def read_section(screen: Any, section: SectionSpec, cfg: Any) -> tuple[dict[str, Any], list[str]]:
    """Read a section's widgets: `(changes, problems)`, only keys whose value changed.

    A missing widget is a problem for the log, not an exception: the pane may not be composed
    yet, and the other fields must still be saved.
    """
    changes: dict[str, Any] = {}
    problems: list[str] = []
    for spec in section.fields:
        try:
            raw = _read_widget(screen, spec)
        except NoMatches:
            problems.append(f"{section.name}: #{spec.widget_id} is not mounted")
            continue
        value, error = spec.coerce(raw)
        if error:
            problems.append(error)
            continue
        current = getattr(cfg, spec.key, None)
        if value != current:
            changes[spec.key] = value
    return changes, problems


def collect_changes(screen: Any, section: SectionSpec, cfg: Any | None = None) -> dict[str, Any]:
    """`read_section` for the save handlers: logs the problems, returns the changes."""
    if cfg is None:
        from pentool.core.config import get_config

        cfg = get_config()
    changes, problems = read_section(screen, section, cfg)
    for problem in problems:
        logger.warning("settings: %s", problem)
    return changes


# ── The panes ────────────────────────────────────────────────────────────────
# Widget ids come from `SettingsScreen.compose()`; `test_settings_fields.py` fails when a spec
# names an id that the screen no longer composes, so a renamed widget cannot silently stop
# being saved.

INTERFACE = SectionSpec(
    "interface",
    (
        FieldSpec(
            "tooltips_enabled",
            "set-tooltips",
            "bool",
            label="Hints on hover",
            widget_label="Show tooltips",
        ),
        FieldSpec(
            "panel_icons",
            "set-panel-icons",
            "option",
            label="Panel icons",
            # Kept in sync with `SettingsScreen._PANEL_ICONS` by `test_settings_fields.py`.
            choices=(("Unicode", "unicode"), ("ASCII", "ascii"), ("Emoji", "emoji")),
        ),
    ),
)

PROXY = SectionSpec(
    "proxy",
    (
        FieldSpec("proxy_host", "set-proxy-host", "text", label="Listen host", require_text=True),
        FieldSpec("proxy_port", "set-proxy-port", "int", label="Listen port", minimum=1, maximum=65535),
    ),
)

PROJECT = SectionSpec(
    "project",
    (
        FieldSpec(
            "auto_save_interval",
            "set-autosave-interval",
            "int",
            label="Auto-save interval (min)",
            placeholder="0 = disabled",
            minimum=1,
        ),
        FieldSpec(
            "auto_save_enabled",
            "set-autosave-enabled",
            "bool",
            label="Auto-save enabled",
            widget_label="Enable auto-save",
        ),
    ),
)

NETWORK = SectionSpec(
    "network",
    (
        FieldSpec(
            "default_user_agent",
            "set-user-agent",
            "text",
            label="User-Agent",
            placeholder="Mozilla/5.0 ...",
            require_text=True,
        ),
        FieldSpec("request_timeout", "set-req-timeout", "int", label="Request timeout (s)", minimum=1),
        FieldSpec("connect_timeout", "set-conn-timeout", "int", label="Connect timeout (s)", minimum=1),
        FieldSpec("max_redirects", "set-max-redirects", "int", label="Max redirects", minimum=0),
        FieldSpec(
            "verify_ssl",
            "set-verify-ssl",
            "bool",
            label="Verify SSL",
            widget_label="Verify SSL certificates",
        ),
        FieldSpec(
            "collaborator_url",
            "set-collaborator-url",
            "text",
            label="Collaborator URL",
            placeholder="https://xxx.oastify.com",
        ),
        FieldSpec(
            "scan_marker_enabled",
            "set-scan-marker-enabled",
            "bool",
            label="Custom request header",
            widget_label="Add this header to every request of this project",
        ),
        FieldSpec(
            "scan_marker_name",
            "set-scan-marker-name",
            "text",
            label="Header Name",
            require_text=True,
            paste=True,
        ),
        FieldSpec("scan_marker_value", "set-scan-marker-value", "text", label="Header Value", paste=True),
        # Intruder payload prefix (BUG-36): a short marker put in front of the
        # injected value and highlighted in the response.
        FieldSpec(
            "payload_prefix",
            "set-payload-prefix",
            "text",
            label="Payload prefix",
            placeholder="e.g. xsspwn",
            paste=True,
        ),
        FieldSpec(
            "payload_prefix_enabled",
            "set-payload-prefix-enabled",
            "bool",
            label="Use payload prefix",
            widget_label="Prepend the prefix to the injected payload",
        ),
        # The one switch of the OAST collaborator (design §5): on → the app shows the
        # capture URL and the scanner uses it in SSRF/RCE payloads. The URL itself is
        # read-only and lives on the Collab tab, not in this pane.
        FieldSpec(
            "oast_enabled",
            "set-oast-enabled",
            "bool",
            label="OAST collaborator",
            widget_label="Use the Pentool OAST collaborator",
        ),
        # The per-host request limit is a project-scoped setting (stored in
        # `project_settings`, see services/host_limit.py), not a config.yaml key:
        # its two widgets are composed by hand in the Network pane, like the
        # custom request header, and saved by SettingsScreen directly.
    ),
)

PRIVACY = SectionSpec(
    "privacy",
    (
        FieldSpec(
            "send_crash_reports",
            "set-send-crash-reports",
            "bool",
            label="Crash Reporting",
            widget_label="Send anonymous crash reports",
        ),
        FieldSpec(
            "check_updates",
            "set-check-updates",
            "bool",
            label="Auto-update check",
            widget_label="Check for updates at startup",
        ),
        FieldSpec(
            "auto_scope",
            "set-auto-scope",
            "bool",
            label="Auto Scope",
            widget_label="Add hosts to scope automatically",
        ),
    ),
)
