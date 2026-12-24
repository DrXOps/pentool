# QA findings — 2026-12-18 (task QA-PROCESS-2026-12-18)

Tested tree: `main` HEAD `dca772a`, then `f8f7ddb` after concurrent fixes; Windows venv
`C:\Users\DocX\Projects\.venv-win\Scripts\python.exe` (pytest 9.1.1, Python 3.12.16,
textual 8.2.8, aiohttp 3.14.3). Every repro command below is a single shell call from
`workdir=C:\Users\DocX\Projects\pentool` with the tmp_path workaround
(`PYTHONPATH=develop\devops`, `-p pytest_tmp_777`, `-p no:cacheprovider`, unique `--basetemp`).

Repo state note: the working tree changed under another agent while this check ran
(`3ee7c40` → `dca772a` → `c93edb8` → `f8f7ddb`). QA-BUG-1 and QA-BUG-2 were found on
`dca772a` and were fixed upstream before this report was written (QA-BUG-1 by `f8f7ddb`,
QA-BUG-2 by `c93edb8`). QA-BUG-3 is live at `f8f7ddb`.

---

## QA-BUG-1 — CRITICAL (Open on dca772a; fixed by f8f7ddb) — "Send to Scanner" kills the TUI

- **Severity:** critical — the whole TUI process dies (`FATAL EXCEPTION`).
- **User path:** Proxy → HTTP History → select a request → `Ctrl+S` (or click
  «Send to Scanner»), or Proxy → host «Send to Scanner». The Proxy screen posts
  `SendHostToScanner`/`SendToScanner`; `PentoolApp.on_send_host_to_scanner` /
  `on_send_to_scanner` mounts the Scanner and calls
  `scanner.action_new_tab(initial_url=..., claim_pristine=True)`, which calls
  `TabbedContentPanel.claim_or_create` → `close_tab(example_tab)`.
- **Expected:** Scanner opens with exactly one tab holding the target; no exception.
- **Actual (on dca772a):**
  `FATAL EXCEPTION: No Tab with id '--content-tab-scan-tab-1'` —
  `ValueError: No Tab with id '--content-tab-scan-tab-1'` raised from
  `textual/widgets/_tabs.py:580` `ContentTabs.validate_active` while processing the
  queued `TabActivated` for the just-closed example tab. The base class catches only
  `NoMatches`; Textual 8.2.8 raises `ValueError`, so it escapes Textual's message loop
  as fatal. Also seen: the new tab's body failed to mount
  (`_mount_tab_content: failed to mount tab body: No nodes match '#scan-tab-1'`).
- **Suspect:** `pentool/tui/widgets/tab_panel.py:58-62` (`_SafeTabbedContent._watch_active`
  catches only `NoMatches`), and `:49-56` (`_on_tabs_tab_activated` same), with
  `textual/widgets/_tabs.py:580`. Trigger named in `pentool/tui/widgets/tab_panel.py:502`
  (`claim_or_create`).
- **Repro (fails on dca772a, passes on f8f7ddb):**
  ```
  $env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
  C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/qa/test_qa_bug1_send_to_scanner_crash.py -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qabug1 --timeout=240 -p no:logging
  ```
  Result on dca772a: `1 failed` —
  `AssertionError: TUI crashed on Send to Scanner: ValueError("No Tab with id '--content-tab-scan-tab-1'")`.
  Result on f8f7ddb: `1 passed`.
- **Regression test:** `tests/qa/test_qa_bug1_send_to_scanner_crash.py`
  (real entry point: `app.post_message(SendHostToScanner(...))`).
- **Why the old tests missed it:** `tests/unit/tui/test_scanner_claim_pristine.py`
  called `screen.action_new_tab(claim_pristine=True)` directly on an already-mounted
  screen, so no queued activation for a removed tab ever went through Textual's pump.

---

## QA-BUG-2 — HIGH (Open on dca772a; fixed by c93edb8) — Intruder network error is an empty string

- **Severity:** high — the adaptive-limits safety stop never triggers; the user gets a
  blank reason and the attack keeps hammering a dead endpoint.
- **User path:** Intruder → template with a dead target (`127.0.0.1:1`) → `Start` with
  adaptive limits on. Every result's `error` is `''`, `IntruderResult.error == ''`, log
  line prints `INTRUDER: _send_request #1 error:` with nothing after the colon.
  `AdaptiveLimits.observe(error='')` takes the `if error:` branch as false and records
  the outcome as a *success* (`_on_success`), so the «100% network errors → stop the
  attack» rule never fires (`decisions == []`, `attack.stop_reason == ''`).
- **Expected:** the error string names the failure (e.g. `TimeoutError`), the adaptive
  controller records a failure and after enough failures stops the attack with a reason.
- **Actual (on dca772a):** `IntruderResult.error == ''`, `decisions == []`,
  `attack.stop_reason == ''`, one result only, `[ERROR] INTRUDER: _send_request #1
  error: ` (empty after the colon).
- **Suspect:** `pentool/modules/intruder.py:944-946` (`error_msg = str(exc)` — a bare
  `asyncio.TimeoutError()` has an empty `str()`); consumed at
  `pentool/modules/intruder.py:831-837` (`error=result.error` →
  `IntruderLimits.observe`, `pentool/modules/intruder_limits.py:122` `if error:`).
- **Repro:**
  ```
  $env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
  C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/integration/test_intruder_adaptive_live.py -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qabug2 --timeout=240 -p no:logging
  ```
  On dca772a: `test_a_refused_target_stops_the_attack_with_the_reason` fails
  (`AssertionError: 100 % сетевых ошибок должны остановить атаку`). On f8f7ddb: passes.
- **Regression test:** `tests/unit/modules/test_intruder_error_text.py` (added by the
  fix) and the existing live test above.

---

## QA-BUG-3 — HIGH (found 2026-12-18; FIXED upstream by e32cf0d) — the blocking unit gate fails: ADR-6 broad-except ratchet

- **Severity:** high — `tests/unit` is the only blocking CI gate (`ci.yml:111`) and it is
  red; `ci.yml:108` runs the same tool directly and is also red. This is an automated
  gate failure, not a subjective check.
- **User path:** none (build/CI gate). The developer or CI runs the unit suite /
  `tools/check_broad_except.py`; the build must fail, but the repo ships it red, so a
  real regression cannot be distinguished from the standing failure.
- **Expected:** `python tools/check_broad_except.py` exits 0 — per-file counts of blind
  `except Exception` must not grow.
- **Actual:**
  ```
  check_broad_except: new blind `except Exception` that neither logs nor re-raises (BLE001, ADR-6):
    pentool/mcp/tools.py: 0 -> 1
    pentool/services/collab/client.py: 0 -> 1
    pro/pentool/modules/scanner/checks/xss.py: 5 -> 6
  ```
- **Suspect (all three sites catch `Exception`/bare with no log and no re-raise):**
  - `pentool/mcp/tools.py:254` — `except Exception as exc:  # defensive: never traceback to the agent`
  - `pentool/services/collab/client.py:90` — `except Exception:` (JSON decode of the error body)
  - `pro/pentool/modules/scanner/checks/xss.py:93` — `except Exception: pass` inside
    `_is_html_response`, added by the BUG-47 fix in PRO commit `1102f78`. The file was
    at baseline 5 and is now at 6; the other five handlers (`:544`, `:556`, `:571`,
    `:584`, `:638`) predate the change and were already counted.
  - baseline: `tools/broad_except_baseline.json` has xss.py at 5 and no entry for
    `pentool/mcp/tools.py` or `pentool/services/collab/client.py`.
- **Repro:**
  ```
  $env:PYTHONIOENCODING='utf-8'; C:\Users\DocX\Projects\.venv-win\Scripts\python.exe tools\check_broad_except.py
  ```
  Result: exit code 1, output above. Same via the pytest wrapper:
  ```
  $env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
  C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/unit/test_broad_except_ratchet.py -q --no-header --tb=short -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qabug3 --timeout=120 -p no:logging
  ```
  Result: `1 failed, 3 passed` — `test_baseline_not_exceeded`.
- **Fix direction:** log with `logger.exception`/`logger.debug`, narrow the exception, or
  re-raise; do not run `--update` to launder growth (the ratchet is downward-only by design).

---

## QA-BUG-4 — MEDIUM (found 2026-12-18; FIXED by QA 2026-12-19) — 7 e2e tests fail on stale UI assertions

- **Severity:** medium — TUI regressions are invisible because the e2e suite is red;
  CI marks the e2e job `continue-on-error: true` (`.github/workflows/tests.yml:97`).
- **User path:** run `pytest tests/e2e`.
- **Expected:** green.
- **Actual:** 44 collected, 7 failed (junit counts, 2026-12-19T00:01):
  - `test_app_lifecycle.py::TestAppLifecycle::test_proxy_screen_in_dom` — asserts
    `app.query(ProxyScreen)` at startup; module screens are lazy-mounted now, so nothing
    is in the DOM until the tab is opened. Test asserts the old eager mount.
  - `test_intruder_screen.py` (3 tests) — `#btn-start` no longer exists; Intruder attack
    buttons are per-tab `#btn-tab-start-<tab_id>` (`IntruderScreen._TabId.BTN_TAB_START`,
    `pentool/tui/screens/intruder/screen.py:177`, built at `:607`).
  - `test_navigation.py::test_switch_to_decoder` and `::test_multiple_switches` — assert
    `cs.current == "screen-decoder"`; Decoder is now a sub-tab of Utils, so the module
    screen is `screen-utils` (see `module_catalog.CATALOG` — Utils, hotkey U, and
    `UTILS_TABS`).
  - `test_repeater_screen.py::TestRepeaterScreen::test_send_button_present` — looks for a
    `.hdr-act` with `data_action == "send"`; Repeater moved Send into the tab's row
    (`RepeaterScreen.header_spec()` at `pentool/tui/screens/repeater/screen.py:257` has
    only `new_tab`/`close_tab`).
- **Suspect (test staleness, not product):** the files above. They must be rewritten
  against the real ids, not deleted — the behaviour they were meant to guard is still
  required.
- **Repro:**
  ```
  $env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
  C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/e2e -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qabug4 --timeout=120 -p no:logging
  ```
  Result: `7 failed, 37 passed` (44 collected). `--junitxml` gives the counts exactly.
- **Note:** two further e2e tests were being added concurrently
  (`tests/e2e/test_scanner_send_reclaims_example_tab.py`, added by the BUG-44 fix work);
  they were failing on dca772a and pass on f8f7ddb.

---

## QA-BUG-5 — MEDIUM (found 2026-12-18; FIXED by QA 2026-12-19 except 7 env-only) — 37 integration tests fail; most are stale or fixture-bound

- **Severity:** medium — the integration suite is red (116 collected, 37 failed, junit
  2026-12-19T00:03), so it cannot guard anything. The CI job is `continue-on-error: true`
  (`.github/workflows/tests.yml:62,:74`).
- **Classification of the 37:**
  1. **dict `filters=` vs `FilterSpec` (6 tests, `test_http_storage.py`)** —
     `_build_where(self, filters: FilterSpec | None)` calls `filters.is_empty`
     (`pentool/storage/http_storage.py:526`); the tests still pass dicts
     (`test_http_storage.py:225`, `:292`, `:304`), so
     `AttributeError: 'dict' object has no attribute 'is_empty'`. The production API was
     changed to `FilterSpec` in commit `387b70d`; the tests are stale. The only remaining
     dict caller in production is `pentool/cli/proxy.py:127-135` (`pentool proxy history`),
     and that CLI group is not registered in `pentool/cli/main.py` (only `license` and
     `mcp` are added), i.e. dead code today.
  2. **lazy-mounted screens (`test_navigation.py` 9, `test_new_features.py` 7):
     `assert app.query(ProxyScreen)` / `#request-list` / `#btn-start` / `#grep-*` right
     after startup. Screens mount on first visit (`_switch_to` → `run_worker(_activate_module)`
     at `pentool/tui/app.py:1471`), so the test needs to wait for the mount.
  3. **aiohttp 3.14 mock (`test_repeater_service.py` 2)** —
     `ClientResponse.__init__() missing 1 required keyword-only argument: 'stream_writer'`
     from the aioresponses mock (installed aiohttp 3.14.3). Environment/tooling: the
     PRO-side code has already moved off `format_response_raw` for this reason
     (`pentool/modules/intruder.py:936-943`).
  4. **sandbox socket (`test_proxy_client_live.py` 5)** — the proxy daemon subprocess
     cannot open its command socket under this sandbox (`RuntimeError: proxy daemon did
     not come up on its command socket`, `pentool/proxy/client.py:126`). Environment-
     dependent; re-check on a normal machine before filing as product.
  5. **`test_intercept_timing.py` 4** — not triaged in this round (needs the intercept
     timing harness); listed as a follow-up.
- **Repro:** the integration command in `tests/qa/README.md` §3; `--junitxml` for counts.

---

## QA-BUG-6 — LOW (environment-dependent; FIXED by QA 2026-12-19 with a documented tolerance) — rate-limit unit tests flake on Windows timer granularity

- **Severity:** low, environment-dependent.
- **User path:** run `tests/unit/modules/test_scan_engine_rate_limit.py`.
- **Actual:** 3 of the 7 tests fail consistently in this environment:
  `test_limiter_spaces_requests_evenly`, `test_engine_caps_requests_made_inside_a_check_scan`,
  `test_engine_honours_the_project_per_host_limit` — measured gaps are 0.078 s or
  0.079 s against a threshold of `0.08` (`assert all(gap >= 0.08 for gap in gaps)`).
  The gaps alternate 0.079/0.125/0.094/0.109 — the Windows sleep granularity (~15 ms)
  quantises the 100 ms interval.
- **Suspect:** the test tolerance, not the limiter:
  `tests/unit/modules/test_scan_engine_rate_limit.py:99,:126,:188`. Needs a tolerance
  margin (e.g. 0.07) or a fake clock.
- **Repro:** the single-file command for that path in `tests/qa/README.md` §3.
- **Note:** do not weaken the assertion silently; record the tolerance decision.

---

## QA-BUG-7 — LOW (environment-dependent) — 5 more unit failures on this machine (sandbox/POSIX assumptions)

- `tests/unit/modules/test_proxy.py::TestProxyServerStartStop::test_start_and_stop` —
  `ValueError: reuse_port not supported by socket module` (`pentool/modules/proxy.py:102`):
  the test passes `reuse_port=True`, unsupported on Windows.
- `tests/unit/services/test_ai_provider_ids.py` (2) —
  `MCPBackend: не удалось запустить сервер: [WinError 5] Отказано в доступе` — spawning a
  subprocess is blocked by the DSH sandbox, not a product defect.
- `tests/unit/utils/test_cert.py` (2) — expects POSIX modes `700`/`600`, gets `777`/`666`
  on Windows.
- `tests/unit/utils/test_lightpanda.py` (2) — expects `/usr/local/bin/lightpanda`, gets a
  backslash path on Windows.
- All seven are cross-platform test assumptions; they do not indicate a product bug.
- **Repro:** the unit command in `tests/qa/README.md` §3 (`--junitxml` for counts).

---

## QA-BUG-8 — MEDIUM (LIVE at f8f7ddb) — the 30 planned integration scenarios are not implemented

- **Severity:** medium (process gap, not a code crash) — the plan
  `develop/plans/integration-scenarios.md` lists S1..S30 and M1..M8, and there are **zero**
  `tests/integration/test_scenario_*.py` files. Only M1/M2 (`tests/integration/test_mouse_smoke.py`)
  and the BUG-46 click test exist. See the coverage map in `tests/qa/README.md` §5 for the
  per-scenario and per-fix breakdown.
- **Suspect:** absence of tests; the CI workflows additionally allow the TUI jobs to fail
  (`tests.yml:62,74,97,118,143` `continue-on-error: true`).
- **Repro:**
  ```
  Get-ChildItem -Path tests -Recurse -Filter "test_scenario_*.py"
  ```
  Result: no output.

---

## QA-BUG-9 — HIGH (found 2026-12-19, fixed upstream while QA ran) — Intruder Start/Pause/Stop buttons never update

- **Severity:** high — the attack controls lie about the attack state.
- **User path:** open Intruder (`I`), start an attack, press Pause/Resume or Stop —
  the per-tab button `#btn-tab-start-<tab_id>` must change between "▶ Start" /
  "▮▮ Pause" / "▶▶ Resume", and `#btn-tab-stop-<tab_id>` must enable/disable.
- **Expected:** `_refresh_tab_actions()` rewrites the label/disabled flags from
  `tab.running` / `tab.paused`.
- **Actual (on f8f7ddb):** the button stays "▶ Start" forever and Stop stays disabled.
  `_refresh_tab_actions()` (`pentool/tui/screens/intruder/screen.py:475`) reads
  `self._active_tab_id`, and `_active_tab_id` was initialised to `None` at `:317`
  and **never assigned anywhere** in the class or its MRO (verified with
  `'_active_tab_id' in c.__dict__` for every class in the MRO → all False). So
  `_refresh_tab_actions()` and `_apply_license_limits()` (`:1668`) both returned
  early; `adaptive:` never refreshed either.
- **Suspect:** `pentool/tui/screens/intruder/screen.py:317` (attribute initialised
  but never set), consumed at `:475` and `:1668`.
- **Repro:**
  ```
  $env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
  C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/qa/test_qa_bug9_intruder_tab_buttons.py -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qabug9 --timeout=240 -p no:logging
  ```
  On f8f7ddb: `3 failed, 1 passed` (the fresh-tab case passes because the initial
  label is "▶ Start"). Fixed upstream with an `_active_tab_id` property reading the
  tab panel; on the fixed tree `4 passed`.
- **Regression tests:** `tests/qa/test_qa_bug9_intruder_tab_buttons.py` (4 cases) and
  the rewritten `tests/e2e/test_intruder_screen.py` (3 cases).
- **Why the old tests missed it:** the old e2e suite looked for `#btn-start`
  (a leftover from the single-tab screen) and the unit test
  `tests/unit/tui/test_intruder_buttons.py:147` set `screen._active_tab_id = "t1"`
  by hand, so the missing producer was never noticed.

---

## QA-BUG-10 — MEDIUM (fixed during QA) — stale e2e/integration tests hid the above defects

- **Severity:** medium (process; the tests are in QA's own write zone).
- **Status:** fixed by QA in this round (see `tests/qa/README.md` §4 for the exact
  list and decisions). After the fixes: `tests/e2e` 44/44 green, `tests/integration`
  109/116 (7 environment-only), `tests/unit` 3760/3767 (7 environment-only, 105 skipped).
- **Suspect:** the stale tests themselves — `test_app_lifecycle.py`,
  `test_intruder_screen.py`, `test_navigation.py` (e2e + integration),
  `test_new_features.py`, `test_repeater_screen.py`, `test_tui_events.py`,
  `test_http_storage.py`, `test_intercept_timing.py`, `test_scan_engine_rate_limit.py`.
- **Repro:** the suite commands in `tests/qa/README.md` §3.

---

## QA-BUG-11 — NOTE (fixed by `e32cf0d`) — QA-BUG-3 closed upstream

QA-BUG-3 above was fixed upstream in `e32cf0d` (the three handlers now log/narrow).
This entry only records that the blocking gate is green again; no action for QA.
At `f8f7ddb` `tools/check_broad_except.py` exits 0 and
`tests/unit/test_broad_except_ratchet.py` passes.

---

## 2026-12-19 — перепроверка журнала bugs-tui (BUG-38..47)

# Recheck журнала TUI-багов (BUG-38 … BUG-47) — 2026-12-19

Проверка по коду (grep-подтверждение evidence) + прогон тестов. Журнал
`develop/bugs-tui.md` не редактировался (не зона QA).

Команда прогона (workdir `pentool/`):

```
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8'; \
  python.exe -m pytest \
  tests/unit/tui/test_scanner_stats_refresh.py tests/e2e/test_scanner_detail_click_only.py \
  tests/e2e/test_scanner_start_sends_host_to_target.py tests/unit/modules/test_xss_check.py \
  tests/unit/tui/test_mixin_surface.py tests/qa/test_qa_bug43_dialog_compact.py \
  -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=... -p no:logging
```

Результат: `59 passed` (exit code 0). Состав: test_scanner_stats_refresh 2,
test_scanner_detail_click_only 3, test_scanner_start_sends_host_to_target 2,
test_xss_check 45, test_mixin_surface 6, test_qa_bug43_dialog_compact 1.

## Матрица вердиктов

| id | verdict | evidence (file:line) | test that proves it | what remains |
|----|---------|----------------------|---------------------|--------------|
| BUG-38 | OWNER-TICKED | `pentool/tui/screens/settings/screen.tcss:34` `SettingsScreen .paste-row { height: 1; width: auto; layout: horizontal; }` | — (headless-проверка в журнале; в прогоне не участвует) | Владелец поставил `[x]`; перенести в DONE.md. |
| BUG-39 | NEEDS OWNER REPRO | Кода-фикса нет; запись сама просит у владельца команду запуска, `log_level`, фрагмент лога и скриншот HTTP History (`develop/bugs-tui.md:22-29`) | — (не тест-верифицируемо) | Ждать данные от владельца; журнал оставить. |
| BUG-40 | FIXED | `pro/pentool/tui/screens/scanner/screen.py:2633` `_start_stats_timer`, `:2643` `_stop_stats_timer`, `:2622` старт таймера, `:2614`/`:2628`/`:644` остановка | `tests/unit/tui/test_scanner_stats_refresh.py` (2 passed) | Живая проверка владельцем счётчиков Requests/AI. |
| BUG-41 | FIXED | Scanner: `pro/pentool/tui/screens/scanner/screen.py:1999-2000` `for target in targets: self._send_url_to_target(target)` (коммит 837f414, после efe8cc1). Recon-часть — PRO-раннер (fixed 2026-12-16, `_add_host_to_sitemap`; в текущем дереве grep по `pro/` имён не нашел — функция могла быть переименована/в другом модуле). | `tests/e2e/test_scanner_start_sends_host_to_target.py` (2 passed) | Recon-часть проверить в живом приложении; `_add_host_to_sitemap` найти/подтвердить отдельно. |
| BUG-42 | OWNER-TICKED | `pentool/tui/screens/intruder/screen.py:612` подпись `"🧠 Smart"`; `:601` комментарий о фиксе; `:2649` тост `🧠 Smart: added …` | — (владелец отметил `[x]`) | Перенести в DONE.md. |
| BUG-43 | FIXED | `pentool/tui/dialogs/base_dialog.tcss:18-22` правило `BaseDialog .compact { border: none; height: 1; padding: 0 1; }` (комментарий `:13-17`) | `tests/qa/test_qa_bug43_dialog_compact.py` (1 passed; печатает `Select height=1`, `Input height=1`) | Живая проверка диалогов Smart/Generate/Checks владельцем. |
| BUG-44 | FIXED | `pentool/tui/app.py:2777`, `:2801`, `:2872` — `scanner.action_new_tab(..., claim_pristine=True)` во всех трёх путях; комментарии `:2775`, `:2797` ссылаются на BUG-44 | `tests/e2e/test_scanner_send_reclaims_example_tab.py`, `tests/qa/test_qa_bug1_send_to_scanner_crash.py` (в текущий прогон не входили — см. примечание) | Прогнать два теста BUG-44 отдельной командой при следующем прогоне; живая проверка владельцем. |
| BUG-45 | FIXED | `pro/pentool/tui/screens/scanner/screen.py:114` `class ScannerScreen(RequestContextMenuMixin, AppMixin, NotifyMixin, BaseModuleScreen)`; гвард `tools/check_mixin_surface.py` | `tests/unit/tui/test_mixin_surface.py` (6 passed) | Живая проверка «Open in browser» и прочих пунктов контекстного меню владельцем. |
| BUG-46 | FIXED | Решение принято: детали открываются только по клику/выбору строки, Escape скрывает (код-строка отдельным grep в этом прогоне не подтверждалась) | `tests/e2e/test_scanner_detail_click_only.py` (3 passed) | Живая проверка владельцем: находка не раскрывает панель сама. |
| BUG-47 | FIXED | `pro/pentool/modules/scanner/checks/xss.py:57-58` `_unescaped_payload_in_body` («True only when the payload's tag skeleton is reflected unescaped»), использование в `:487`; вспомогательные `_marker_in_body:49`, `_normalize_html_entities:119`, `_is_html_response:86` | `tests/unit/modules/test_xss_check.py` (45 passed) | Живая проверка на внешнем сайте (владелец подтвердил FP); можно переносить в DONE.md. |

## Что удалить из журнала

Все пункты ниже имеют доказательство в коде и/или зелёный тест — их можно перенести
в `DONE.md` и убрать из `bugs-tui.md`:

- **BUG-38** — `.paste-row { height: 1 }`, владелец отметил `[x]`.
- **BUG-40** — таймер статистики + тест `test_scanner_stats_refresh.py` (2 passed).
- **BUG-41** — `_send_url_to_target(target)` в `action_start_scan` + тест
  `test_scanner_start_sends_host_to_target.py` (2 passed); Recon-часть сделана 2026-12-16.
- **BUG-42** — подпись `🧠 Smart`, владелец отметил `[x]`.
- **BUG-43** — правило `.compact` в `base_dialog.tcss` + тест
  `test_qa_bug43_dialog_compact.py` (1 passed).
- **BUG-44** — `claim_pristine=True` во всех путях `app.py` (2777, 2801, 2872);
  тесты `test_scanner_send_reclaims_example_tab.py`, `test_qa_bug1_send_to_scanner_crash.py`
  (существуют; в этот прогон не входили).
- **BUG-45** — `NotifyMixin` в MRO `ScannerScreen` + гвард `check_mixin_surface.py` +
  `test_mixin_surface.py` (6 passed).
- **BUG-46** — тест `test_scanner_detail_click_only.py` (3 passed), решение зафиксировано.
- **BUG-47** — `_unescaped_payload_in_body` требует неэкранированный скелет тега;
  `test_xss_check.py` (45 passed).

## Что оставить

- **BUG-39** — NEEDS OWNER REPRO: кода-фикса нет, журнал ждёт от владельца команду
  запуска, `log_level`, фрагмент лога и скриншот HTTP History. Оставить в
  `bugs-tui.md` до получения данных.

## Примечания / риски

- Тесты BUG-44 (`test_scanner_send_reclaims_example_tab.py`, `test_qa_bug1_send_to_scanner_crash.py`)
  не входили в заданную команду прогона; их результат в этом отчёте не проверен.
- `_add_host_to_sitemap` (Recon-часть BUG-41) не найден grep по `pro/` — возможно,
  переименован; Scanner-часть BUG-41 подтверждена кодом и тестом.
- Во время прогона тесты печатают `Select height=1 width=28` / `Input height=1 width=8`
  (диагностический вывод теста BUG-43) — это не ошибка.

---

## 2026-12-20 — QA-регрессия релиза 0.6.3 (task QA-0.6.3-REGRESSION)

Дерево: HEAD `4409a7e` (`release: bump MCP server version to 0.6.3`, поверх `b0cd0d1`,
цикл 0.6.3: OAST collaborator, удаление rooms UI, opacity/translucent, bump 0.6.3).
Окружение: `C:\Users\DocX\Projects\.venv-win\Scripts\python.exe`, workdir
`C:\Users\DocX\Projects\pentool`, `PYTHONPATH=develop\devops`, `PYTHONIOENCODING=utf-8`,
флаги `-q --no-header -p no:cacheprovider -p pytest_tmp_777 --basetemp=... -p no:logging`.
Прогон ограничен целевыми наборами (весь suite не запускался).

| # | Команда (файлы) | Результат |
|---|---|---|
| 1 | `tests/unit/tui/test_oast_collab_screen.py tests/unit/tui/test_settings_ai_save.py tests/unit/tui/test_settings_fields.py tests/unit/tui/test_settings_host_limit.py tests/unit/tui/test_module_catalog.py tests/unit/core/test_config.py tests/unit/modules/test_oob.py` (basetemp `qa063a`/`qa063c`, junit) | `148 passed, 0 failed, 0 skipped` — exit 0 |
| 2 | `tests/integration/test_oast_worker_routes.py tests/integration/test_proxy_service.py tests/e2e/test_url_no_browser_makes_one_request.py tests/unit/tui/test_history_without_screen.py` (basetemp `qa063b`, junit) | `18 passed, 0 failed, 0 skipped` — exit 0 |
| 3 | `tests/unit/tui/test_hotkey_settings_is_honest.py` (basetemp `qa063d`) | `6 passed` — exit 0 |
| 4 | `tests/unit/tui/test_css_hygiene.py tests/unit/tui/test_check_tui_css.py` (basetemp `qa063e`) | `61 passed, 1 skipped` — exit 0; skip: `test_css_hygiene.py:170` `menu_bar.tcss is loaded dynamically or is dead` (существующий маркер, не регрессия) |

Итого: 233 passed, 0 failed, 1 skipped (предсуществующий). Падений нет — все целевые
наборы зелёные. Лимит в 6 вызовов pytest исчерпан (юнит-набор запускался дважды для
сверки счётов через junit). Живая проверка TUI в этом цикле не выполнялась: задача
ограничена регрессией целевых наборов.

---

## QA-P0-D1 — HIGH (found 2026-12-22 live P0-07; FIXED — live retest 2026-12-23 PASS) — Scanner target save crashed the TUI with `IntegrityError: UNIQUE constraint failed: scanner_tabs.tab_uid`

- **Severity:** high — the whole TUI process died on entering a target URL in a restored project.
- **User path:** open a project that already has a `scanner_tabs` row (restored Scanner tab), `S` → click Target field → enter `http://127.0.0.1:18999/` → Enter.
- **Expected:** target is saved/updated in place; one `scanner_tabs` row per `tab_uid`; no exception.
- **Actual (on `develop @ 1a628a4`, 2026-12-22):** `IntegrityError: UNIQUE constraint failed: scanner_tabs.tab_uid` — `pro/pentool/api/scanner_tab_repository.py:62` (`INSERT`) via `pro/pentool/api/scanner_api.py:288` (`save_tab`); Textual worker exception, screen froze, `PENTOOL_EXIT=0` (`develop/qa/e2e-refresh-2026-12-21.md` §2 P0-07, §3).
- **Fix:** `pro/pentool/api/scanner_tab_repository.py:55-63` — single atomic `INSERT … ON CONFLICT(tab_uid) DO UPDATE SET tab_name = excluded.tab_name, target_url = excluded.target_url, updated_at = datetime('now')` (upsert); regression tests `tests/unit/api/test_scanner_tab_repository_upsert.py` (2 passed).
- **Live retest (2026-12-23, `develop @ 995ebcd`, WSL, isolated profile `/tmp/ptqa-p0-07b/fresh`, PRO licence activated):**
  - fresh profile: `S` → target `http://127.0.0.1:18999/` → Enter → screen alive, no `IntegrityError`/`Traceback`; `scanner_tabs` = `[('cff9f9099d7344e7bb21eaf8ec63d529', 'Scan 1', 'http://127.0.0.1:18999/')]` # pragma: allowlist secret
  - restored project (same profile restarted; existing `scanner_tabs` row with the same `tab_uid`): `S` → restored tab `Scan 1` with target, `Loaded 10 findings from DB.`; target edited (`…/` → `…/x` → `…/`) and Enter → no exception; `scanner_tabs` still one row with the same `tab_uid` and `http://127.0.0.1:18999/`.
  - scan ran in both: `START 1 target(s), 2 checks` → `DONE Scan complete. 110 requests sent.` → findings rows (10 fresh / 20 restored).
  - `grep -c 'IntegrityError' pentool.log` = `0`; evidence: `develop/qa/2026-12-23-live-p0-07-scanner.md` §«Повторный live-прогон 2026-12-23».
- **Status:** FIXED — QA-P0-D1 closed by QA after the live retest (2026-12-23). Not to be confused with the two separate defects found in the same retest below.

## QA-SCAN-1 — MEDIUM (found 2026-12-23 live P0-07 retest; OPEN) — first `⚑ False+` click on a finding discovered in the current live scan is a silent no-op

- **Severity:** medium — the user sees `Marked as false positive`, but the mark is not persisted (`vulnerabilities.false_positive` stays 0); it disappears on reload unless clicked again after the automatic DB reload.
- **User path:** run a scan → click a finding row (twice/Enter) → `⚑ False+`.
- **Expected:** `UPDATE vulnerabilities SET false_positive = 1 WHERE id = ?` hits the row; `[FP]` prefix and `fp_rows` in DB.
- **Actual (live, `develop @ 995ebcd`):** toast shown, DB `fp_rows` unchanged (0 in fresh run); second click after the automatic reload persisted (`fp_rows: 1`, `fp_ids=[(10, 'open_redirect', 1)]`, `[FP]` in the table).
- **Suspect:** live-discovered `Finding.id` is a UUID (`pro/pentool/modules/scanner/base.py:30`), while `vulnerabilities.id` is INTEGER; `save_findings` (`pro/pentool/modules/scanner/engine.py:850-900`) does not write the row id back to the `Finding`; `mark_false_positive` (`engine.py:962-970`) compares `id = ?` against the UUID → 0 rows; `_mark_fp_worker` (`pro/pentool/tui/screens/scanner/screen.py:3034-3063`) reports success regardless.
- **Not verified:** behaviour for scanner findings imported/reloaded (`get_findings` sets numeric id — works, observed in the restored scenario). Production code not changed; report only.

## QA-SCAN-2 — HIGH (found 2026-12-23 live P0-07 retest; OPEN) — `📥 Export ▼` → any format crashes the TUI (`AttributeError`, FATAL EXCEPTION), no report file on disk

- **Severity:** high — the whole TUI process dies when exporting findings.
- **User path:** Scanner with findings → `📥 Export ▼` → choose `📄 Markdown` (same path for `🌐 HTML` / PRO formats).
- **Expected:** FileSelectorDialog opens; report written to disk; app alive.
- **Actual (live, `develop @ 995ebcd`, both fresh and restored scenarios):**
  `2026-12-23 00:40:55 [ERROR] pentool.tui.app: FATAL EXCEPTION: '_ScanTabState' object has no attribute 'targets'`;
  `File ".../pro/pentool/tui/screens/scanner/screen.py", line 2894, in _on_select` → `self._export_findings(action)`;
  `File ".../pro/pentool/tui/screens/scanner/screen.py", line 2913, in _export_findings` →
  `target=self._active_tab.targets[0] if self._active_tab and self._active_tab.targets else ""` → `AttributeError: '_ScanTabState' object has no attribute 'targets'`;
  terminal `PENTOOL_EXIT=0`; `ls /tmp/ptqa-p0-07b/fresh/*.md` → `No such file or directory`.
- **Suspect:** `_ScanTabState` (`screen.py:50-94`) has `last_targets` / `last_crawled_targets`, no `targets`; the exception escapes the menu callback unguarded.
- **Repro:** `develop/qa/2026-12-23-live-p0-07-scanner.md` §«Повторный live-прогон 2026-12-23», сценарии (a) шаг 8 и (b) шаг 8. Production code not changed; report only.


