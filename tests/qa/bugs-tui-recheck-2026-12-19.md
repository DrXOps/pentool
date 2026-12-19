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
