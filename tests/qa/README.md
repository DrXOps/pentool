# QA process — why fixes were missed, and the mandatory post-fix protocol

**Date:** 2026-12-18 (task QA-PROCESS-2026-12-18).
**Scope:** `pentool/tests/**`. This document defines how QA checks a fix before the
coordinator ships it. It is written after the owner reported
«после последних правок я увидел много косяков, но тестировщик их не нашёл».

## 1. Root cause: why the previous QA round missed the owner's defects

1. **Unit mocks of the module under test instead of the user's entry point.**
   `tests/unit/tui/test_scanner_claim_pristine.py` calls
   `screen.action_new_tab(claim_pristine=True)` directly. The owner presses
   §Send to Scanner§ / `Ctrl+S`, which goes through `PentoolApp.on_send_to_scanner`
   / `on_send_host_to_scanner` → `ensure_module_screen` → `action_new_tab` → the
   real Textual message pump. The direct call never mounts the screen, never
   races the tab restore and never feeds a queued `TabActivated` through
   `_SafeTabbedContent`. Result: the unit test stayed green while the real path
   crashed the TUI with `FATAL EXCEPTION: ValueError("No Tab with id
   '--content-tab-scan-tab-1'")` (QA-BUG-1).
2. **Asserting «the method exists / no exception was raised» instead of the
   observable result.** `tests/e2e/test_repeater_screen.py::test_new_tab_action`
   ends with `# No exception — the test passed`; the Intruder suite asserts
   `#btn-start` exists while the real per-tab button is `#btn-tab-start-<tab>`.
   Those tests silently stopped testing anything when the UI was refactored.
3. **The real integration scenarios are a plan, not code.**
   `develop/plans/integration-scenarios.md` lists S1..S30 + M1..M8. There are
   **zero** `tests/integration/test_scenario_*.py` files. Only M1/M2
   (`test_mouse_smoke.py`) and M6 (`test_scanner_detail_click_only.py`) exist.
   Everything the owner does end-to-end (Send to Scanner, Intercept edit+forward,
   Intruder start→pause→stop) is unimplemented.
4. **Every TUI gate is allowed to fail.**
   `.github/workflows/tests.yml` marks integration (`:62`, `:74`), e2e (`:97`),
   security (`:118`) and performance (`:143`) with `continue-on-error: true`.
   Unit tests alone are blocking (`ci.yml:111`). A TUI regression therefore cannot
   fail CI — it just turns the e2e job yellow.
5. **Stale suites hide signal.** On the day of this check `tests/e2e` fails 7/44
   and `tests/integration` fails 37/116 (see §4). The failures are mostly
   outdated assertions against refactored UI (`#btn-start` → `#btn-tab-start-*`,
   `screen-decoder` → `screen-utils`, dict `filters=` → `FilterSpec`, daemon
   sockets not reachable in the sandbox). Nobody sees the one new crash in that
   noise.
6. **No mandatory re-verification after a fix.** The last round claimed BUG-40..46
   fixed and added narrow tests; the owner found the same class of defect again
   because no one ran *the owner's exact path* against the built app afterwards.

## 2. Mandatory post-fix verification protocol

For **every** user-visible fix the coordinator must receive all four items,
otherwise the fix is not accepted:

1. **Reproduce the owner's exact path** — the sentence from the report becomes one
   scripted step: «Send to Scanner from Proxy» = Proxy screen → post
   `SendHostToScanner` → Scanner opens; «Start/Pause/Stop» = click the real
   button; «Ctrl+S» = `pilot.press("ctrl+s")`. No shortcut through `_private`
   helpers unless the helper **is** the entry point the binding calls.
2. **Real entry point** — app messages, `action_*` methods bound in
   `BINDINGS`, `@on(...)` handlers, CLI `CliRunner().invoke(cli, [...])`,
   `click`/`pilot.click` on a widget id, or the MCP stdio server. `screen._x()`
   called directly does **not** count as evidence for a user-visible fix.
3. **Observable assertion** — assert state the user can see: the active screen,
   widget text/value, tab count, row count, file on disk, notification text,
   `app._exception is None`. Not «no exception was raised», not a mock call
   count, not a private attribute unless it is the documented state model.
4. **No-mock-for-the-fix rule** — mock only the boundaries the plan names
   (`develop/plans/integration-scenarios.md`: HTTP client, EventBus, CA/updater,
   clipboard, file dialogs, clocks). Never mock the screen, the tab panel, the
   message handler or the function being fixed. If the test replaces the module
   under test, it is not evidence.
5. **Regression minimum** — after the fix run at least:
   `tests/unit` (blocking) + `tests/e2e` + the touched `tests/integration`
   files + the new/updated test. Paste the command and the exact result.
6. **A new test that fails before and passes after.** Record the pre-fix result
   in the report. If the defect cannot be reproduced in a test, say so explicitly
   with the commands you ran.

## 3. Exact gate commands for this environment

Environment facts (2026-12-18, Windows; WSL is **not** reachable — do not use it):

- Python: `C:\Users\DocX\Projects\.venv-win\Scripts\python.exe` (3.12.16, pytest 9.1.1, textual 8.2.8).
- `workdir` = `C:\Users\DocX\Projects\pentool` (use the tool's `workdir`, never `cd`).
- **tmp_path workaround**: pytest creates `basetemp` with mode 0o700, which under
  the DSH sandbox makes child `mkdir` fail with `PermissionError WinError 5`. Set
  `PYTHONPATH` to the devops helper and load the plugin `pytest_tmp_777`.
- `PYTHONIOENCODING=utf-8` — the console is cp1251 and `tools/check_layers.py`
  crashes without it.
- Pass `-p no:cacheprovider` and a unique `--basetemp` under `.coord-run\`.
- Issue **one** command per shell call (no `;`, no `2>&1` next to git/wrangler).

Per gate (copy the whole line into the shell tool):

```powershell
# Unit suite (blocking gate). Expected today: pass (0 failed).
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/unit -q --no-header -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\unit1 --timeout=120

# E2E (Textual Pilot, real app). Today: 44 collected, 7 failed — baseline, all stale-test failures listed in §4.
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/e2e -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\e2e1 --timeout=120 -p no:logging

# Integration (live services + TUI). Today: 116 collected, 37 failed — see §4 for the classification.
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/integration -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\int1 --timeout=120 -p no:logging

# The QA regression guard for this task (real app entries; must stay green).
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/qa -q --no-header --tb=line -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\qa1 --timeout=240 -p no:logging

# Single test during triage
$env:PYTHONPATH='C:\Users\DocX\Projects\pentool\develop\devops'; $env:PYTHONIOENCODING='utf-8';
C:\Users\DocX\Projects\.venv-win\Scripts\python.exe -m pytest tests/e2e/test_navigation.py -q --no-header --tb=short -p no:cacheprovider -p pytest_tmp_777 --basetemp=C:\Users\DocX\Projects\pentool\.coord-run\one1 --timeout=120 -p no:logging
```

Notes:

- `-p no:logging` suppresses the per-test log capture and cuts output from MBs to
  a few lines; drop it when you need the log to diagnose a failure.
- `--tb=line` gives one line per failure; `--tb=short` when you need the assertion.
- `tests/integration` includes live-socket tests (`test_proxy_client_live.py`
  spawns the proxy daemon; `test_intruder_adaptive_live.py` binds a real local
  HTTP server). In this sandbox the daemon socket cannot come up, so
  `test_proxy_client_live` fails locally; treat it as environment-dependent and
  re-check on a normal machine before filing it as a product defect.
- Known environment noise: `PytestUnhandledThreadExceptionWarning: Event loop is
  closed` from aiosqlite worker threads after a TUI test exits — not a product
  failure, but it obscures the real summary line; use `--junitxml` to read counts.
- Do **not** run `git`, `wrangler` or `cd` chained; the shell guard rejects `;`
  and `2>&1` in the same call. Run `git status`/`git log` as their own call.
- The repo's working tree changes under another agent while QA runs. Record the
  `git log -1 --oneline` you tested against in every report.

## 4. Baseline after the QA-BUG-4/5/6 test fixes (2026-12-19, HEAD f8f7ddb + concurrent fixes)

Recorded with the commands in §3 (junit counts):

| Suite | Collected | Failed | Classification |
|---|---:|---:|---|
| `tests/unit` | 3767 | 7 (105 skipped) | all this-machine environment: Windows `reuse_port`, sandboxed subprocess spawn, POSIX modes/paths — QA-BUG-7 |
| `tests/e2e` | 44 | 0 | green after rewriting the 7 stale tests (QA-BUG-4) |
| `tests/integration` | 116 | 7 | sandbox proxy daemon (5, `test_proxy_client_live.py`) + aiohttp 3.14 mock (2, `test_repeater_service.py`) — environment, not product |
| `tests/qa` | 9 | 0 | QA guard (QA-BUG-1/9 regressions, S28 Utils hotkey, BUG-43 dialog height) |

Before the fixes (start of 2026-12-18): `tests/e2e` 7 failed / 44, `tests/integration` 37 failed / 116,
`tests/unit` 1 error + 9 failed / 3767. The three suites' remaining failures are environment-only.

**CI follow-up (outside QA's write zone):** commit `831298d` added seven `--deselect`
lines to `.github/workflows/tests.yml` for the 7 stale e2e tests listed below. All 7 now
pass, so those `--deselect` lines must be removed to restore the coverage (the e2e job is
blocking now, so a re-broken test would otherwise be invisible again).

The `tests/unit` count was taken with logging enabled (`-p no:logging` removes the `caplog`
fixture; with it a file that uses `caplog` errors with `fixture 'caplog' not found`). Drop
`-p no:logging` when a file uses `caplog` or you need the log.

`tests/unit` is the only gate that is blocking in CI (`ci.yml:111`, plus `ci.yml:108` running
the broad-except tool); `tests.yml` marks the TUI gates `continue-on-error: true`.

**Test-fix decisions recorded (not silent weakening):**

- `tests/integration/test_http_storage.py` (6 filters): dict `filters=` → `FilterSpec`
  (`FilterOp.EQ/LIKE/BETWEEN`). The production API changed in commit `387b70d`;
  the tests were stale.
- `tests/e2e/test_intruder_screen.py` (3): rewritten against the real per-tab ids
  `#btn-tab-start-<tab_id>` / `#btn-tab-stop-<tab_id>`; they exposed QA-BUG-9 (now fixed upstream),
  so unlike the old versions they assert the real label, not just the presence of a node.
- `tests/e2e/test_app_lifecycle.py` (1): lazy-mount — `P` hotkey + wait instead of an eager
  `app.query(ProxyScreen)`; asserts the screen is mounted and `app._exception is None`.
- `tests/e2e/test_navigation.py` (2): `screen-decoder` → `screen-utils` + active sub-tab
  `utils-decoder` (Decoder merged into Utils).
- `tests/e2e/test_repeater_screen.py` (1): Send is a per-tab button (`#rep-act-send-<tab_id>`),
  not a `.hdr-act`.
- `tests/integration/test_navigation.py` (9), `test_new_features.py` (7), `test_tui_events.py` (4):
  lazy mounted screens — added `_open()` / wait helpers and real ids
  (`#intruder-filter-bar-<tab>`, `#btn-filter-apply`, header `scope_rules` action,
  `#btn-tab-start-<tab>`).
- `tests/integration/test_intercept_timing.py` (4): `#intercept-editor` → `#intercept-panel`
  (`ContentPanel.get_text()`); Forward/Drop are header actions and stay clickable by design
  (`ProxyScreen.header_spec`), so the drop assertion reads the hint line instead of
  `button.disabled`.
- `tests/unit/modules/test_scan_engine_rate_limit.py` (3): timing tolerance — per-gap bound
  `>= 0.08` replaced with `min >= 0.5*interval` and `avg >= 0.9*interval` (Windows asyncio timer
  granularity is ~15.6 ms; the limiter itself is correct: gaps alternate 0.079/0.125 with the
  right average). Unpaced requests (~0.0001 s gaps) still fail both bounds.

## 5. Coverage map (scenarios and recent fixes)

`develop/plans/integration-scenarios.md` S1..S30 and M1..M8:

- **Implemented as real-entry tests:**
  - **M1 (Proxy sub-tabs by mouse):** `tests/integration/test_mouse_smoke.py::test_click_module_tab_and_proxy_subtab`, `::test_click_ws_then_back_to_http_history`.
  - **M2 (history row → details):** **not covered** — `test_mouse_smoke` only clicks
    module/sub-tab chips; `tests/e2e/test_proxy_screen.py` mounts Proxy but never selects
    a row or checks `#req-editor`/`#resp-viewer`.
  - **M6 (Scanner details: click opens, Esc hides):** `tests/e2e/test_scanner_detail_click_only.py` — but it calls `screen.on_data_table_row_selected(...)` and `screen.action_hide_detail()` directly, not a mouse click/Esc key; still a real screen state change, not the user's click.
  - **S28 (hotkeys/navigation):** partial — `tests/e2e/test_navigation.py` presses P/R/I/S; `tests/qa/test_qa_s28_utils_hotkey.py` (new) presses `D` and asserts the active Utils sub-tab. D/C/Q no longer covered by e2e because the module screen is now `screen-utils`.
- **Not implemented (0 tests):** S1..S27, S29, S30; M3, M4, M5, M7, M8.
  The `tests/integration/test_scenario_*.py` files the plan names do not exist.

Recent fixes and their real-entry coverage:

| Fix | Has a real-entry-point test? | Where / what is missing |
|---|---|---|
| BUG-40 Scanner counters | **no** | `tests/unit/tui/test_scanner_stats_refresh.py` (unit, reads `_ScanTabState`); no test drives a scan and reads `scan-requests-*`; `state.req_sent` is set from callbacks → a live-scan test is needed |
| BUG-41 Scanner/Recon → Target | **no** | no test asserts the target host appears in Target after `Start` |
| BUG-43 dialog compactness | **no** | no test opens `SmartPayloadsDialog`/`ChecksDialog` and measures control height; `Check` rule applies only to `BaseDialog`-inheriting dialogs whose own `DEFAULT_CSS` overwrites it — untested |
| BUG-44 Send to Scanner reclaims example tab | **partially** | `tests/e2e/test_scanner_send_reclaims_example_tab.py` (added concurrently — drives `app.on_send_to_scanner`/`on_send_host_to_scanner`); still no mouse/key binding (`Ctrl+S` on Proxy) test and no UI observation of the active tab label |
| BUG-45 Scanner context menu `notify_user` | **partially** | `tests/unit/tui/test_mixin_surface.py` (MRO/`hasattr` guard); no test clicks a context-menu item on Scanner and asserts the notification |
| BUG-46 Scanner details auto-open | **partially** | `tests/e2e/test_scanner_detail_click_only.py` calls `on_data_table_row_selected` / `action_hide_detail` directly; a real click/Esc on `#findings-table` is not tested |
| BUG-47 XSS false positive | **yes (unit)** | `tests/unit/modules/test_xss_check.py::test_analyze_escaped_reflection_is_not_xss`; no end-to-end scan against a local echo server |
| MCP server (`pentool mcp serve`) | **yes (unit)** | `tests/unit/mcp/test_mcp_server.py` drives `serve(stdin, stdout)`; the CLI command `pentool mcp serve` is not invoked through `CliRunner` |
| Collab client | **yes (unit)** | `tests/unit/services/test_collab_client.py` (mocked urllib); no test of `mask_payload_for_share` through `post_event` real request path |
| CLI `--config` starts TUI | **yes (unit, CliRunner)** | `tests/unit/cli/test_cli_main.py::test_config_flag_alone_starts_the_tui` — real `cli` entry point, `PentoolApp` mocked (TUI launch is the only boundary) |
| Autosave worker-name uniqueness | **no** | `tests/unit/tui/test_mixin_surface.py`/`test_exit_diagnostics_task_name` do not exercise two saves in the same clock tick; no real autosave round-trip |
| Filter bar compact inputs | **no** | `tests/unit/tui/...` no test that `FilterBarWidget` rows are height 1 after `compact=True` |
| Number field | **no** | no test asserts the field's height/compact layout in the real screen |
| Scanner/Recon fixes BUG-40/41 (PRO) | **no** | `tests/unit/tui/test_scanner_stats_refresh.py` mocks state; Recon→Target untested at the app level |

## 6. Findings

See `tests/qa/findings-2026-12-18.md` for the numbered defects found in this round
(QA-BUG-1..QA-BUG-8), each with the exact user path, expected vs actual, repro
command, and the suspect `file:line`.
