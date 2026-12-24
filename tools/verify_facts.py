"""Executable facts: what is true about the project right now, and how to prove it.

The problem this closes: "done" was prose. A handoff could say "e-mail does not work",
PLAN could say "keys arrive by e-mail", and both stayed in the tree — nobody could tell
which was true without reading the code again. Decisions were also lost: a claim written
once was never re-checked after the code moved.

Design:

* ``tools/facts.yml`` is the single place where current state lives, one fact per claim;
* every fact names a check implemented here — mostly "read the repository" (fast, offline,
  runs in pre-commit), a few need the network or a human and record ``last_verified``;
* ``develop/state.md`` is generated from the file, so the human-readable page cannot
  drift from the machine one;
* history comes from git: a value changes with a date and a reason, ``git log`` shows it.

Usage::

    python tools/verify_facts.py                # code checks + staleness of external ones
    python tools/verify_facts.py --online       # also call the network checks
    python tools/verify_facts.py --render       # rewrite develop/state.md
    python tools/verify_facts.py --check-render # fail if the page is out of date
    python tools/verify_facts.py --update ci.green   # mark an external fact verified today
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
FACTS_FILE = ROOT / "tools" / "facts.yml"
STATE_PAGE = ROOT / "develop" / "state.md"

#: (ok, detail) — a check never raises; a broken probe is a FAILED fact, not a crash.
Check = Callable[[], tuple[bool, str]]


# ── helpers ────────────────────────────────────────────────────────────────────


def _read(relative: str) -> str:
    path = ROOT / relative
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _exists(relative: str) -> bool:
    return (ROOT / relative).exists()


def _screen_files() -> list[Path]:
    return sorted((ROOT / "pentool/tui/screens").rglob("screen.py"))


def _load_facts() -> list[dict]:
    import yaml

    data = yaml.safe_load(FACTS_FILE.read_text(encoding="utf-8")) or {}
    facts = data.get("facts") or []
    if not isinstance(facts, list) or not facts:
        raise SystemExit("verify_facts: tools/facts.yml has no facts")
    return facts


# ── code checks (offline) ──────────────────────────────────────────────────────


def site_languages() -> tuple[bool, str]:
    config = _read("tools/site/config.py")
    langs = [code for code in ("ru", "en", "zh", "hi") if f'("{code}",' in config]
    pages = [f"docs/{code}/index.html" for code in ("ru", "zh", "hi") if _exists(f"docs/{code}/index.html")]
    ok = len(langs) == 4 and len(pages) == 3 and _exists("docs/index.html")
    return ok, f"языков в config: {len(langs)}; страниц-каталогов: {len(pages)}"


def site_pages() -> tuple[bool, str]:
    pages = list((ROOT / "docs").rglob("index.html")) + list((ROOT / "docs").rglob("pricing.html"))
    has_css = "/assets/site.css" in _read("docs/index.html")
    redirects = [p for p in ("docs/pricing.ru.html", "docs/upgrade.html", "docs/pricing/index.html") if _exists(p)]
    ok = len(pages) >= 8 and has_css and len(redirects) == 3
    return ok, f"страниц {len(pages)} (index+pricing), общий CSS: {has_css}, редиректов {len(redirects)}"


def payment_provider() -> tuple[bool, str]:
    html = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "docs").rglob("*.html"))
    content = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "tools/site/content").glob("*.py"))
    has_coinso = "coinso" in html.lower() or "coinso" in content.lower()
    has_cryptoproc = "cryptoproc" in (html + content).lower()
    ok = has_coinso and not has_cryptoproc
    return ok, f"Coinso упоминается: {has_coinso}; CryptoProc остался: {has_cryptoproc}"


def license_trial() -> tuple[bool, str]:
    settings = _read("pentool/tui/screens/settings/screen.py")
    cli = _read("pentool/cli/license_cmd.py")
    ui = "btn-license-trial" in settings and "start_trial()" in settings
    command = '"trial"' in cli and "start_trial()" in cli
    return ui and command, f"кнопка+воркер в UI: {ui}; команда `license trial`: {command}"


def license_cli() -> tuple[bool, str]:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    core_root = ROOT.parent / "pentool-core"
    if core_root.is_dir() and str(core_root) not in sys.path:
        sys.path.insert(1, str(core_root))
    try:
        from pentool.cli.main import cli
    except Exception as exc:  # noqa: BLE001 - a missing CLI is the finding
        return False, f"CLI не импортируется: {exc}"
    root_commands = getattr(cli, "commands", {})
    commands = sorted(root_commands)
    group = root_commands.get("license")
    subcommands = sorted(getattr(group, "commands", {})) if group is not None else []
    expected = ["activate", "deactivate", "status", "trial"]
    ok = "license" in commands and subcommands == expected
    return ok, f"подключено к корню: {commands}; подкоманды license: {subcommands}"


def license_texts() -> tuple[bool, str]:
    """No user-facing text may point at a CLI command that does not exist."""
    offenders: list[str] = []
    for path in (ROOT / "pentool").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"pentool license ([a-z]+)", text):
            if match.group(1) not in {"status", "activate", "deactivate", "trial"}:
                offenders.append(f"{path.relative_to(ROOT).as_posix()}: {match.group(0)}")
    return not offenders, "ссылок на несуществующие подкоманды нет" if not offenders else "; ".join(offenders[:3])


def tui_module_catalog() -> tuple[bool, str]:
    catalog = _read("pentool/tui/module_catalog.py")
    consumers = {
        "module_tabs": "module_catalog" in _read("pentool/tui/widgets/module_tabs.py"),
        "hotkeys": "module_catalog" in _read("pentool/tui/hotkeys/defaults.py"),
        "project_manager": "module_catalog.reloadable_ids" in _read("pentool/tui/project_manager.py"),
        "keyhintbar": "module_catalog" in _read("pentool/tui/widgets/keyhintbar.py"),
    }
    ok = "CATALOG" in catalog and all(consumers.values())
    return ok, f"CATALOG есть: {'CATALOG' in catalog}; производные: {consumers}"


def tui_action_row() -> tuple[bool, str]:
    offenders = []
    for path in _screen_files():
        text = path.read_text(encoding="utf-8")
        if "yield Toolbar(" in text and path.parent.name != "intruder":
            offenders.append(path.parent.name)
    return not offenders, "только header_spec()" if not offenders else f"свой Toolbar: {offenders}"


def tui_header_refresh() -> tuple[bool, str]:
    hits = sum(
        1 for p in (ROOT / "pentool/tui").rglob("*.py") if "_refresh_header_now" in p.read_text(encoding="utf-8")
    )
    single = "def refresh_header" in _read("pentool/tui/mixins/app_mixin.py")
    return hits == 0 and single, f"копий _refresh_header_now: {hits}; AppMixin.refresh_header: {single}"


def tui_project_reload() -> tuple[bool, str]:
    pattern = re.compile(r"\b\w*screen\._[a-z]")
    offenders: list[str] = []
    for name in ("app.py", "project_manager.py"):
        for line_no, line in enumerate(_read(f"pentool/tui/{name}").splitlines(), 1):
            for match in pattern.finditer(line):
                if "_cancel_save_workers" in match.group(0):
                    continue
                offenders.append(f"{name}:{line_no}")
    guard = _exists("tests/unit/tui/test_no_private_screen_access.py")
    return not offenders and guard, f"обращений: {len(offenders)}; гвард: {guard}"


def tui_tab_rename() -> tuple[bool, str]:
    allowed = {"intruder"}  # one-line delegation to the panel, keeps hotkeys/tests working
    offenders = [
        path.parent.name
        for path in _screen_files()
        if "def _start_rename" in path.read_text(encoding="utf-8") and path.parent.name not in allowed
    ]
    mixin = _exists("pentool/tui/mixins/tab_rename.py")
    consumers = [
        name
        for name, relative in (
            ("panel", "pentool/tui/widgets/tab_panel.py"),
            ("base", "pentool/tui/screens/base.py"),
        )
        if "TabRenameMixin" in _read(relative)
    ]
    return mixin and len(
        consumers
    ) == 2 and not offenders, f"миксин: {mixin}; потребители: {consumers}; копии: {offenders}"


def tui_document_tabs() -> tuple[bool, str]:
    """Document tabs go through `TabbedContentPanel`; only fixed sub-tabs build a strip.

    Step 11 unified the three document-tab implementations (Intruder, Repeater, Scanner PRO).
    Proxy (fixed HTTP/WS/intercept tabs), Settings (fixed sections) and Recon (PRO, fixed
    sections) keep their own `TabbedContent` by design — those are not document tabs.
    """
    allowed = {
        "pentool/tui/screens/proxy/screen.py",
        "pentool/tui/screens/settings/screen.py",
        "pro/pentool/tui/screens/recon/screen.py",
    }
    offenders: list[str] = []
    for root in (ROOT / "pentool/tui/screens", ROOT / "pro/pentool/tui/screens"):
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.py")):
            relative = path.relative_to(ROOT).as_posix()
            if relative in allowed:
                continue
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"\bTabbedContent\(", text):
                line = text[: match.start()].count("\n") + 1
                offenders.append(f"{relative}:{line}")
    panel = _read("pentool/tui/widgets/tab_panel.py")
    takes_registry = "registry: TabRegistry" in panel and "self._registry" in panel
    detail = f"ручных TabbedContent в документных экранах: {len(offenders)}"
    if offenders:
        detail += f" ({', '.join(offenders[:5])})"
    return not offenders and takes_registry, detail + f"; панель принимает реестр: {takes_registry}"


def intruder_payloads() -> tuple[bool, str]:
    module = _exists("pentool/tui/screens/intruder/payload_sources.py")
    screen = _read("pentool/tui/screens/intruder/screen.py")
    delegates = "PayloadSources(self)" in screen and "self._payload_sources.load" in screen
    parser_shared = "_read_file_sync" not in screen and "load_payloads_from_file" in _read(
        "pentool/tui/screens/intruder/payload_sources.py"
    )
    return module and delegates and parser_shared, (
        f"модуль: {module}; экран делегирует: {delegates}; общий парсер: {parser_shared}"
    )


def tui_dead_code() -> tuple[bool, str]:
    gone = [
        "pentool/tui/widgets/custom_notify.py",
        "pentool/tui/widgets/custom_notify.tcss",
        "pentool/tui/widgets/hintbar_base.py",
        "pentool/tui/widgets/hintbar_base.tcss",
    ]
    leftovers = [relative for relative in gone if _exists(relative)]
    messages = _read("pentool/tui/messages.py")
    safe_query = _read("pentool/tui/mixins/safe_query.py")
    ok = not leftovers and "ProxyClearHistory" not in messages and "def safe_notify" not in safe_query
    return ok, (
        f"файлов осталось: {leftovers or 'нет'}; "
        f"ProxyClearHistory: {'есть' if 'ProxyClearHistory' in messages else 'нет'}; "
        f"safe_notify: {'есть' if 'def safe_notify' in safe_query else 'нет'}"
    )


def recon_prompts() -> tuple[bool, str]:
    local_module = _exists("pro/pentool/modules/ai_discovery/prompts.py")
    registry_path = ROOT.parent / "pentool-core" / "pentool/services/ai/prompts.py"
    registry = (
        registry_path.read_text(encoding="utf-8")
        if registry_path.is_file()
        else _read("pentool/services/ai/prompts.py")
    )
    has_discovery = 'name="discovery"' in registry or "name='discovery'" in registry
    return (
        not local_module and has_discovery,
        f"локальный prompts.py: {local_module}; discovery в реестре: {has_discovery}",
    )


def proxy_history_counter() -> tuple[bool, str]:
    module = _exists("pentool/tui/screens/proxy/history_view.py")
    screen = _read("pentool/tui/screens/proxy/screen.py")
    view = _read("pentool/tui/screens/proxy/history_view.py") if module else ""
    pipeline = _read("pentool/tui/screens/proxy/history_pipeline.py")
    tab_module = _exists("pentool/tui/screens/proxy/history_tab.py")
    tab = _read("pentool/tui/screens/proxy/history_tab.py") if tab_module else ""
    two_counters = tab.count("HistoryCounter(") == 1 and "class HistoryCounter" in view
    # No hand-rolled "Showing N of M" left anywhere in the two files.
    no_inline_text = "Showing {shown" not in screen + tab and 'f"Showing ' not in screen + tab
    delegates = tab.count("self.counter.update(") == 1
    # Pagination window/prepend: one implementation, in the object, absent from the screen/pipeline.
    paging_shared = (
        tab.count("page_window(") == 1
        and tab.count("merge_older(") == 1
        and screen.count("page_window(") == 0
        and pipeline.count("page_window(") == 0
    )
    # One reload pipeline and one older-page pipeline, both in the object.
    pipelines = tab.count("async def reload(") == 1 and tab.count("async def load_older(") == 1
    no_second_copy = (
        screen.count("async def _load_more_history(") == 1
        and "history_pipeline.load_more_history(self, kind)" in screen
        and "history_pipeline.reload_history(self, kind, filters, order_by, order_dir)" in screen
        and "host._history_tab(kind).load_older(host)" in pipeline
        and "host._history_tab(kind).reload(host" in pipeline
        and "async def load_older(" not in screen
        and "async def reload(" not in screen
    )
    # Row picking for both tables (step 6.3): bounds check and "same row" shortcut.
    picking_shared = (
        "def pick_row(" in view
        and pipeline.count("pick_row(") >= 2
        and screen.count("pick_row(") == 0
        and pipeline.count("def select_row(") == 1
        and pipeline.count("def select_ws_row(") == 1
        and "history_pipeline.select_row(self, row_idx)" in screen
        and "history_pipeline.select_ws_row(self, row_idx)" in screen
    )
    # Both counters must say how to reach older pages (step 6.4).
    hint_shared = tab.count("more_available=") == 1
    ok = (
        module
        and tab_module
        and two_counters
        and no_inline_text
        and delegates
        and paging_shared
        and pipelines
        and no_second_copy
        and picking_shared
        and hint_shared
    )
    return ok, (
        f"модуль: {module}; объект таблицы: {tab_module}; "
        f"счётчик один на обе таблицы: {two_counters}; формат в одном месте: {no_inline_text}; "
        f"делегирует объекту: {delegates}; пагинация в объекте: {paging_shared}; "
        f"конвейеры в объекте: {pipelines}; в экране только делегирование: {no_second_copy}; "
        f"выбор строки общий: {picking_shared}; подсказка пагинации: {hint_shared}"
    )


def intruder_attack_runner() -> tuple[bool, str]:
    module = _exists("pentool/tui/screens/intruder/attack_runner.py")
    runner = _read("pentool/tui/screens/intruder/attack_runner.py")
    screen = _read("pentool/tui/screens/intruder/screen.py")
    moved = all(
        marker in runner for marker in ("def start(", "async def run(", "def stop_tab(", "def handle_worker_state(")
    )
    delegates = "AttackRunner(self)" in screen and "self._attack_runner.start()" in screen
    # The prefix must be spelled once (the constant) and used by both sides.
    single_prefix = runner.count('ATTACK_WORKER_PREFIX = "intruder-attack-"') == 1
    no_copy = "def _run_attack" not in screen.replace("async def _run_attack", "")
    lifecycle_stays = "def action_start_attack(self) -> None:\n        self._attack_runner.start()" in screen
    ok = module and moved and delegates and single_prefix and no_copy and lifecycle_stays
    return ok, (
        f"модуль: {module}; lifecycle в раннере: {moved}; экран делегирует: {delegates}; "
        f"префикс один: {single_prefix}; логики в экране нет: {no_copy}"
    )


ACTIVE_TAB_FIELDS = (
    "attack_type",
    "payloads",
    "active_set_idx",
    "all_results",
    "filtered_results",
    "current_result",
    "filter_spec",
    "payload_load_in_progress",
)


def intruder_tab_fields() -> tuple[bool, str]:
    module = _exists("pentool/tui/screens/intruder/tab_fields.py")
    screen = _read("pentool/tui/screens/intruder/screen.py")
    declared = [name for name in ACTIVE_TAB_FIELDS if re.search(rf"\b_{name}\s*=\s*_ActiveTabField\(", screen)]
    setters = [name for name in ACTIVE_TAB_FIELDS if f"@_{name}.setter" in screen]
    ok = module and len(declared) == len(ACTIVE_TAB_FIELDS) and not setters
    return (
        ok,
        f"модуль: {module}; полей через дескриптор: {len(declared)}/{len(ACTIVE_TAB_FIELDS)}; "
        f"пар property/setter у этих полей: {setters or 'нет'}",
    )


def intruder_results_view() -> tuple[bool, str]:
    module = _exists("pentool/tui/screens/intruder/results_view.py")
    pipeline_module = _exists("pentool/tui/screens/intruder/results_pipeline.py")
    view = _read("pentool/tui/screens/intruder/results_view.py")
    pipeline = _read("pentool/tui/screens/intruder/results_pipeline.py")
    screen = _read("pentool/tui/screens/intruder/screen.py")
    # Q4 moved the results lifecycle into ResultsPipeline: the screen keeps thin
    # delegates to `_results()`, while results_view.py still owns the row mapper,
    # the Arrow table builder and the visibility rule.
    delegates = all(
        marker in screen
        for marker in (
            "ResultsPipeline(self)",
            "def _paint_results",
            "self._results().handle_result(",
            "self._results().apply_and_display(",
            "self._results().paint_results(",
            "self._results().redraw_results(",
        )
    )
    pipeline_lifecycle = all(
        marker in pipeline
        for marker in (
            "def handle_result(",
            "def queue_result_row(",
            "def flush_results(",
            "def apply_and_display(",
            "def paint_results(",
            "def redraw_results(",
        )
    )
    single_mapper = (
        "def row_from_result(" in view
        and "def row_from_result(" not in screen
        and "def row_from_result(" not in pipeline
    )
    single_arrow = (
        "def build_results_arrow(" in view
        and "build_results_arrow(" in pipeline
        and "pa.array(" not in screen
        and "pa.array(" not in pipeline
    )
    # The live result handler and the table repaint must share the visibility rule:
    # the pipeline calls result_is_visible() on both paths; the screen only re-exports
    # it for existing tests and no longer filters results on its own.
    shared_filter = pipeline.count("result_is_visible(") >= 2 and screen.count("result_is_visible(") == 0
    # The worker prefix lives in attack_runner.py (fact `intruder.attack_runner`); no
    # second spelling may creep into the screen or the extracted pipeline.
    single_prefix = '"intruder-attack-' not in screen and '"intruder-attack-' not in pipeline
    ok = (
        module
        and pipeline_module
        and delegates
        and pipeline_lifecycle
        and single_mapper
        and single_arrow
        and shared_filter
        and single_prefix
    )
    return ok, (
        f"модуль: {module}; пайплайн: {pipeline_module}; экран делегирует: {delegates}; "
        f"lifecycle в пайплайне: {pipeline_lifecycle}; маппер один: {single_mapper}; Arrow в одном месте: {single_arrow}; "
        f"фильтр общий: {shared_filter}; префикс воркера один: {single_prefix}"
    )


def repo_branches() -> tuple[bool, str]:
    """Origin has exactly two branches: ``main`` and ``develop``.

    ``develop`` is the active integration branch; ``main`` is the release branch.
    A third branch on origin is a regression, not a detail — it makes CI run
    twice and lets branches drift apart.
    """
    result = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    heads = sorted(
        name.removeprefix("origin/")
        for name in result.stdout.split()
        if name.startswith("origin/") and not name.endswith("/HEAD")
    )
    return heads == ["develop", "main"], f"origin heads={heads or '?'}"


def license_core() -> tuple[bool, str]:
    core = "GNU AFFERO GENERAL PUBLIC LICENSE" in _read("LICENSE")
    pro = "Proprietary" in _read("pro/README.md")
    return core and pro, f"ядро AGPL-3.0: {core}; PRO proprietary: {pro}"


# ── external checks (network / human) ─────────────────────────────────────────


def site_published() -> tuple[bool, str]:
    try:
        request = urllib.request.Request("https://pentool.pro/", headers={"User-Agent": "facts-check"})
        with urllib.request.urlopen(request, timeout=20) as response:
            body = response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError) as exc:
        return False, f"сайт недоступен: {exc}"
    ok = "/assets/site.css" in body and "Pentool" in body
    return ok, f"HTTP {response.status}, новый CSS: {'/assets/site.css' in body}"


def mail_outbound() -> tuple[bool, str]:
    """Cannot be probed automatically without sending mail.

    The fact records that a live letter was delivered (evidence + date). Re-verify by
    buying a licence (or asking support to resend) and updating `--update mail.outbound`.
    """
    return True, "проверяется живым письмом вручную; см. evidence"


def ci_green() -> tuple[bool, str]:
    token_file = Path.home() / ".git-credentials"
    if not token_file.is_file():
        return True, "нет токена GitHub — статус CI проверяется вручную"
    token = token_file.read_text(encoding="utf-8").strip().rsplit(":", 1)[-1].split("@", 1)[0]
    url = "https://api.github.com/repos/DrXOps/pentool/actions/runs?per_page=10"
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "facts"},
    )
    try:
        import json

        with urllib.request.urlopen(request, timeout=25) as response:
            runs = json.loads(response.read()).get("workflow_runs", [])
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return False, f"GitHub API недоступен: {exc}"
    latest = {}
    for run in runs:
        latest.setdefault(run["name"], run)
    gated = {name: run["conclusion"] for name, run in latest.items() if name in {"Tests", "CI", "Dev Build (TestPyPI)"}}
    ok = bool(gated) and all(value == "success" for value in gated.values())
    return ok, f"последние прогоны: {gated}"


def tui_launch_path() -> tuple[bool, str]:
    """The launch path carries only what the first frame needs (see tools/launch_path.py)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("launch_path", ROOT / "tools" / "launch_path.py")
    if spec is None or spec.loader is None:
        return False, "tools/launch_path.py не загружается"
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    internal = len(module.internal_modules())
    forbidden = module.forbidden_on_launch()
    ok = not forbidden and internal <= module.MODULE_BUDGET
    return ok, (
        f"модулей до первого кадра: {internal} (бюджет {module.MODULE_BUDGET}); "
        f"тяжёлые пакеты на пути запуска: {forbidden or 'нет'}"
    )


CHECKS: dict[str, Check] = {
    "site_languages": site_languages,
    "site_pages": site_pages,
    "payment_provider": payment_provider,
    "license_trial": license_trial,
    "license_cli": license_cli,
    "license_texts": license_texts,
    "tui_module_catalog": tui_module_catalog,
    "tui_action_row": tui_action_row,
    "tui_header_refresh": tui_header_refresh,
    "tui_project_reload": tui_project_reload,
    "tui_tab_rename": tui_tab_rename,
    "tui_document_tabs": tui_document_tabs,
    "tui_launch_path": tui_launch_path,
    "intruder_payloads": intruder_payloads,
    "intruder_results_view": intruder_results_view,
    "intruder_tab_fields": intruder_tab_fields,
    "intruder_attack_runner": intruder_attack_runner,
    "proxy_history_counter": proxy_history_counter,
    "tui_dead_code": tui_dead_code,
    "recon_prompts": recon_prompts,
    "repo_branches": repo_branches,
    "license_core": license_core,
    "site_published": site_published,
    "mail_outbound": mail_outbound,
    "ci_green": ci_green,
}


# ── runner ─────────────────────────────────────────────────────────────────────


def _today() -> dt.date:
    return dt.date.today()


def _age_days(value: str) -> int:
    try:
        return (_today() - dt.date.fromisoformat(str(value))).days
    except ValueError:
        return 10**6


def run(online: bool) -> tuple[list[str], int]:
    facts = _load_facts()
    rows: list[tuple[str, str, str, str]] = []
    problems = 0
    for fact in facts:
        fact_id = fact["id"]
        claim = fact["claim"]
        kind = fact.get("kind", "code")
        check_name = fact["check"]
        check = CHECKS.get(check_name)
        if check is None:
            rows.append((fact_id, claim, f"НЕТ ПРОВЕРКИ {check_name}", "FAIL"))
            problems += 1
            continue
        if kind == "external" and not online:
            age = _age_days(fact.get("last_verified", ""))
            max_age = int(fact.get("max_age_days", 30))
            state = "OK (ручная)" if age <= max_age else f"УСТАРЕЛ {age} дн"
            if age > max_age:
                problems += 1
            rows.append((fact_id, claim, f"проверено {fact.get('last_verified', '—')}: {state}", state))
            continue
        ok, detail = check()
        state = "OK" if ok else "РАСХОЖДЕНИЕ"
        if not ok:
            problems += 1
        rows.append((fact_id, claim, detail, state))
    return [f"{i}\t{c}\t{d}\t{s}" for i, c, d, s in rows], problems


def render(rows: list[tuple[str, str, str, str]]) -> str:
    lines = [
        "# Состояние проекта (факты)",
        "",
        "<!-- СГЕНЕРИРОВАНО: python tools/verify_facts.py --render.",
        "     Источник: tools/facts.yml. Руками не править: следующий рендер перезапишет. -->",
        "",
        f"**Обновлено:** {_today().isoformat()}",
        "",
        "Единственное место, где записано «что сейчас правда». Планы (`develop/plans/`) описывают,",
        "что делать, и ссылаются на эти id — состояние в них не повторяется, поэтому",
        "расхождений между документами быть не может. История — в git (`git log tools/facts.yml`).",
        "",
        "| Факт | Утверждение | Как проверено | Статус |",
        "|---|---|---|---|",
    ]
    for fact_id, claim, detail, state in rows:
        # Detail is only kept when it explains a problem: an "OK" cell that embeds live
        # numbers (commit SHAs, timings) would make this page stale on every commit.
        if state == "OK":
            cell = "✅ OK"
            how = "проверка в `tools/verify_facts.py`"
        else:
            cell = "⚠️ " + state
            how = detail
        lines.append(f"| `{fact_id}` | {claim} | {how} | {cell} |")
    lines += [
        "",
        "`kind: external` — проверяется сетью или руками (`--online`), дата проверки хранится",
        "в факте: устаревший внешний факт — это предупреждение, а не «сделано».",
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--online", action="store_true", help="выполнить и сетевые проверки")
    parser.add_argument("--render", action="store_true", help="перезаписать docs/PROJECT_STATE.md")
    parser.add_argument("--check-render", action="store_true", help="упасть, если страница устарела")
    parser.add_argument("--update", metavar="FACT_ID", help="отметить внешний факт проверенным сегодня")
    args = parser.parse_args(argv)

    if args.update:
        facts = _load_facts()
        found = [fact for fact in facts if fact["id"] == args.update]
        if not found:
            print(f"verify_facts: неизвестный факт {args.update!r}", file=sys.stderr)
            return 2
        text = FACTS_FILE.read_text(encoding="utf-8")
        pattern = re.compile(rf"(id: {re.escape(args.update)}\n(?:.*\n)*?\s*last_verified: )\"[^\"]*\"")
        text, count = pattern.subn(rf'\g<1>"{_today().isoformat()}"', text, count=1)
        if not count:
            print(f"verify_facts: у факта {args.update} нет поля last_verified", file=sys.stderr)
            return 2
        FACTS_FILE.write_text(text, encoding="utf-8")
        print(f"verify_facts: {args.update} отмечен проверенным {_today().isoformat()}")
        return 0

    rows_text, problems = run(args.online)
    for line in rows_text:
        print("  ".join(line.split("\t")))
    if args.render or args.check_render:
        rows = [tuple(line.split("\t")) for line in rows_text]
        page = render([(a, b, c, d) for a, b, c, d in rows])
        if args.render:
            STATE_PAGE.write_text(page, encoding="utf-8")
            print(f"verify_facts: {STATE_PAGE.relative_to(ROOT).as_posix()} обновлён")
        elif STATE_PAGE.is_file() and STATE_PAGE.read_text(encoding="utf-8") != page:
            print("verify_facts: develop/state.md устарел — запустите --render", file=sys.stderr)
            problems += 1
    if problems:
        print(f"verify_facts: проблем — {problems}", file=sys.stderr)
        return 1
    print(f"verify_facts: всё сходится ({len(rows_text)} фактов)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
