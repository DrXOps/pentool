# Отзывчивость TUI: hover и клик

Аудит задержек при наведении и клике. Ветка: `perf/tui-hover-click`.
Ветка `develop` не тронута; изменений в продуктовом коде нет — только этот документ.

## Условия измерения

| | |
|---|---|
| Окружение | WSL Ubuntu, Python 3.14.4, Textual 8.2.8, textual-fastdatatable 0.19.5, Rich 15.0.0 |
| Стенд | headless `App.run_test(size=(120, 40))`, события мыши подаются в `Screen._forward_event` / `Pilot` |
| Таблица стенда | 2000 строк × 7 колонок, `cursor_type="row"`, ширины как у `#request-list` (5/24/8/24/6/8/8) |
| Скрипты | `.claude/tmp/bench_hover*.py`, `bench_click.py`, `bench_append*.py`, `bench_profile.py`, `bench_sort.py`, `bench_cell2.py`, `bench_clip.py` |

Важная поправка к цифрам: `pilot.pause()` (ожидание idle) само стоит ~21 мс, поэтому в отчёте
приведены **дельты** «действие + кадр минус пустой кадр», а не абсолютные значения.
Абсолютные числа на реальном терминале будут ниже, соотношения — те же.

## Что уже в порядке (проверено, править не нужно)

1. **`:hover` в CSS.** Всего 22 правила в `pentool/` и `pro/`; все меняют только
   `color`/`background`, одно — цвет уже существующей рамки (`payload_drop_zone.tcss:8-11`,
   `border: dashed $primary` вместо `dashed $primary-darken-1`, ширина не меняется).
   Ни одно не трогает `padding`/`margin`/`width`/`height`/`display`/`font-size`,
   т.е. relayout на пересечении границы нет.
2. **`transition`/`animate`.** Ни одного в `.tcss` и ни одного `animate(` в коде
   (`app.tcss:237-244` — комментарий, почему анимацию рамки убрали: 335 мс → 257 мс на клик).
3. **Tooltip.** Виджет `Tooltip` в Textual 8 — один `Static` на экран, показывается
   через `display`, а не mount/unmount. Проект своих tooltip-виджетов не монтирует
   (`module_tabs.py:43` — обычный `Static`, переключается `display`).
4. **`ALLOW_SELECT`.** Ни один большой `Static`/`RichLog`/`TextArea` его не включает;
   единственное явное использование — `resize_handle.py:71` (`ALLOW_SELECT = False`).
   (`ALLOW_SELECTOR_MATCH` — это про матчинг `@on(..., "#id")`, к выделению текста отношения не имеет.)
5. **`DataTable`: подсветка строк.** Ход мыши внутри таблицы — 0.28 мс питона на событие,
   без разницы «tooltip включён / выключен / таблица вообще не трогает tooltip»
   (fastdatatable пересобирает tooltip-контент на каждый ход, но кэширует его и это не измеримо).
   Первый вход курсора в таблицу перерисовывает 40 видимых строк (~3.6 мс) — не проблема.
6. **Синхронная сортировка в обработчике.** Proxy и Intruder уже сортируют через SQL + `run_worker`
   (`data_table_mixins.py:117-154`). Собственно `DataTable.sort()` — 0.6-2.9 мс даже на 20 000 строк,
   т.е. выносить сортировку в worker бессмысленно: клик тормозит не она, а перерисовка таблицы (см. ниже).
7. **Обработчики мыши на экранах** (`proxy/screen.py:1856,1888`, `intruder/screen.py:2661`,
   `target/screen.py:580`) — ранние выходы по кнопке/chain, тяжёлых `query_one` в горячем пути нет;
   `_get_selected_host_sync` (`proxy/screen.py:1956`) читает кэш строк, а не БД.

## Топ-5 правок (по эффекту/риску)

| # | Место | Проблема | Эффект | Риск |
|---|---|---|---|---|
| 1 | `pentool/tui/widgets/data_table.py:149-172` | `add_rows()` инкрементирует `_update_count` fastdatatable — эпоху кэша ячеек/строк; каждая живая строка инвалидирует весь видимый viewport | **+75…+90 мс на батч → +10…+21 мс (4-9×)** | средний |
| 2 | `pentool/tui/mixins/clipboard_paste.py:26`, `content_clipboard_mixin.py:44` | чтение/запись буфера обмена синхронно в обработчике клика (спавн `clip.exe`/`powershell.exe`) | **5.3 с (WSL, paste) / 90-130 мс (Windows) → ~0** | низкий-средний |
| 3 | `pentool/tui/screens/intruder/screen.py:2433-2445` | строка результата добавляется по одной, без батча: при атаке таблица перерисовывается непрерывно | **кадры по 70-90 мс → ~10-20 мс, реже** | низкий-средний |
| 4 | `pentool/tui/dialogs/file_selector.py:81-131` | диалог набивает штатный `DataTable` по строке на `mount` + `stat()` каждого файла в UI-потоке | **271 мс на 1000 файлов → ~40-80 мс** | низкий |
| 5 | `pentool/tui/widgets/request_editor.py:125`, `intruder/screen.py:924` | двойной клик делает `area.text.split("\n")` — копия и разбиение всего документа | **11 мс на 5 МБ (≈45 мс на 20 МБ) → <0.1 мс** | очень низкий |

### 1. Живая строка не должна стирать кэш всей таблицы

`ArrowBackendDataTable.add_rows()` → `super().add_rows()` (fastdatatable) делает
`_update_count += 1`. Этот счётчик входит в ключ кэша ячеек, строк и строк отрисовки
(`data_table.py:1886, 2079, 2242`), поэтому после любого добавления перерисовывается
весь viewport: 40 строк × 7 колонок ≈ 0.11-0.15 мс/ячейка ≈ 39-62 мс только на рендер,
плюс layout/компоновка — итого замеренные **+75.3 мс** (без автоскролла) и **+90.5 мс**
(с `scroll_end`, как в реальном хвосте истории) на каждый flush.

При добавлении строки **в конец** индексы существующих строк не сдвигаются, значит
инвалидация не нужна. Проверено: `_update_count` используется только как эпоха кэша
(три ключа кэша + инкременты в `add_column`/`add_rows`/`remove_row`/`sort`), на логику
скролла/курсора/размеров не влияет.

```python
# pentool/tui/widgets/data_table.py
def add_rows(self, records: list[tuple]) -> None:
    prepared = self._coerce_records(records)          # было
    update_count = self._update_count                 # + эпоха кэша fastdatatable
    try:
        result = super().add_rows(prepared)
        # append в конец не сдвигает индексы уже показанных строк:
        # без отката счётчика перерисовывается весь viewport (~75-90 мс на батч).
        self._update_count = update_count             # +
        self.refresh()                                # оставить (грязнит виджет под новую строку)
        self._schedule_fit()
        return result
    except Exception as exc:
        ...
```

Замер (та же таблица, 10 прогонов, медиана):

| сценарий | пустой кадр | добавление + кадр | дельта |
|---|---|---|---|
| было, без автоскролла | 21.1 мс | 96.4 мс | **+75.3 мс** |
| стало, без автоскролла | 20.8 мс | 30.6 мс | **+9.8 мс** |
| было, `scroll_end` | 20.8 мс | 111.2 мс | **+90.5 мс** |
| стало, `scroll_end` | 20.8 мс | 41.7 мс | **+20.9 мс** |

Проверка корректности (скрипт `bench_append3.py`): после добавления строка видна,
`row_count` и `virtual_size` растут, `sort()` после неё работает.

Что покрыть тестами при внедрении: добавление в конец и отрисовка строки; `sort`/`filter`
после добавлений; `_prepend` старых страниц и `_trim` (`set_data` — другой путь, он и должен
сбрасывать кэш); кэш tooltip-а; пины версий (`textual-fastdatatable>=0.18,<0.20` уже в `pyproject.toml:32`).

Осторожно: это опора на внутренний счётчик библиотеки. Если решите не трогать internals —
следующий по эффекту вариант тот же батчинг (п.3) и увеличение debounce под трафиком,
но дешёвого «не перерисовывать всё» без этого не будет.

### 2. Буфер обмена — не в обработчике клика

`paste_from_clipboard()` / `copy_to_clipboard()` (`pentool/utils/copy_as.py:290,423`)
последовательно спавнят `clip.exe`, `powershell.exe`, `tkinter`, `xclip`, `xsel`, GTK, `pyperclip`.
Вызовы стоят прямо в обработчиках клика: `clipboard_paste.py:26`,
`content_clipboard_mixin.py:44`, плюс 9 мест copy (`request_context_menu.py:176,197,232`,
`sequencer:333`, `decoder:290`, `proxy:1382,1434`, `intruder:2740`, `comparer:165`).

Замер (3 прогона):

| среда | paste | copy |
|---|---|---|
| WSL (так гоняет разработчик) | **5349 мс** (медиана), max 5891 | 184 мс, max 338 |
| Windows, системный Python | 88-92 мс | 95-131 мс (первый вызов 927 мс — инициализация Tk) |

Т.е. клик «Paste» в WSL вешает TUI на ~5 секунд; на Windows — на ~0.1 с (заметный «залип» кнопки).
Комментарий в `toolbar_button.py:128-137` про «clip.exe / PowerShell, 100-300 мс» — про это же.

```python
# pentool/tui/mixins/clipboard_paste.py
def on_paste_button_paste_requested(self, event: PasteButton.PasteRequested) -> None:
    event.stop()
    self.run_worker(self._paste_into_button(event.button), exclusive=False)

async def _paste_into_button(self, button: PasteButton) -> None:
    import asyncio
    from pentool.utils.copy_as import paste_from_clipboard

    text = await asyncio.to_thread(paste_from_clipboard)   # UI-поток свободен
    if not text:
        self._notify_paste("Nothing in clipboard", severity="warning")
        return
    widget = self.query_one(f"#{button.target_input}", Input)
    widget.value = f"{widget.value or ''}{text}"
    widget.cursor_position = len(widget.value)
    self._notify_paste("Pasted")
```

То же для `ContentClipboardMixin.on_content_panel_paste_requested/copy_requested` и для
`copy_to_clipboard()` в контекстном меню. Бонус: кнопки уже показывают «✓» на mouse-down
(`toolbar_button.py:127-150`), так что мгновенная реакция видна ещё до ответа буфера.

### 3. Результаты Intruder — батчем, а не строкой на ответ

`_on_result` → `_add_result_row` → `table.add_rows([tuple(row)])` на каждый ответ
(`intruder/screen.py:2412-2449`), без debounce. Пока атака идёт, таблица грязнится
непрерывно: одно добавление — это ~75-90 мс (п.1), т.е. при потоке результатов UI
опускается до 3-10 fps, и hover/клик стоят в очереди за перерисовкой.

Лечение — тот же приём, что уже работает в Proxy (`history_tab.py:276-312`):
очередь + один flush по таймеру + правка п.1.

```python
# _IntruderTabState: pending_rows: list[tuple] = field(default_factory=list); flush_timer = None

def _add_result_row(self, result, tab=None):
    ...
    tab.pending_rows.append(tuple(row))
    if tab.flush_timer is None:
        tab.flush_timer = self.set_timer(0.25, lambda: self._flush_rows(tab))

def _flush_rows(self, tab):
    tab.flush_timer = None
    if not tab.pending_rows:
        return
    rows, tab.pending_rows = tab.pending_rows, []
    table = self._results_table()
    if table is not None:
        table.add_rows(rows)
```

Эффект: число перерисовок падает с «на каждый ответ» до ≤4/с, стоимость каждой — 10-20 мс
после п.1 (вместо 70-90 мс). Риск: поведение автоскролла и `tab.all_results` (он пополняется
по-прежнему сразу) — проверить тестами `test_intruder_*`.

### 4. FileSelectorDialog: список файлов — в worker, таблицу — батчем

`on_mount` → `_load_directory()`: `iterdir()` + `entry.stat()` каждого файла + `table.add_row()`
по строке в **штатный** `textual.widgets.DataTable` (`file_selector.py:81-131`). Замер:
300 записей — 84 мс, **1000 записей — 22 мс набивки + 249 мс первого кадра = 271 мс**
заблокированного UI. Диалог открывается по клику в `PayloadDropZone` (`payload_drop_zone.py:63`)
и кнопкой «Load from file» в Intruder.

```python
def on_mount(self) -> None:
    self.run_worker(self._load_directory_async(), exclusive=True)

async def _load_directory_async(self) -> None:
    entries = await asyncio.to_thread(self._list_dir)      # iterdir + stat
    table = self.query_one("#file-table", ArrowBackendDataTable)   # вместо stock DataTable
    table.set_data(_entries_to_arrow(entries))             # один set_data вместо add_row×N
```

Эффект: ~271 мс → ~40-80 мс (set_data на 2000 строк + кадр = 84 мс в замере), и UI не блокируется
на время `stat()` (сетевые/большие каталоги). Риск низкий: диалог локален, поведение
«двойной клик — войти в каталог» сохраняется (сортировка/выбор строк не меняются).

### 5. Двойной клик не должен копировать весь документ

`_select_word_at_cursor` (`request_editor.py:120-140`) и его копия в Intruder
(`intruder/screen.py:915-937`) делают `lines = area.text.split("\n")`, чтобы взять одну строку.
Замер: 0.1 МБ — 0.1 мс, 1 МБ — 1.4 мс, **5 МБ — 11.1 мс**, 20 МБ — ~45 мс; это чистая работа
на каждый двойной клик по большому ответу.

```python
doc = area.document                     # Textual 8: Document.get_line() -> self._lines[index], O(1)
if row >= doc.line_count:
    return
line = doc.get_line(row)
```

Эффект: стоимость перестаёт зависеть от размера документа. Риск минимальный (семантика та же;
покрыть тестом выделения слова в `test_*request_editor*`, если он есть).

## Дополнительно (мелкое, но бесплатное)

- **`remember_tab` → `config.save()`** в обработчике смены под-вкладки
  (`static_tabs.py:76-90`; вызовы `settings/screen.py:241`, `utils/screen.py:151`):
  `yaml.dump` всего конфига + запись файла = 2.0 мс медиана, 5.0 мс p95 на клик.
  Лечится `save=False` + отложенное сохранение (общий таймер 1-2 с) или worker.
- **`HistoryTab.reload`** (`history_tab.py:177-194`) после `table.set_data(arrow)` ещё раз зовёт
  `_clear_caches()` / `_require_update_dimensions = True` / `refresh()` — `set_data` это уже сделал;
  на стоимость не влияет (тот же тик), но лишний код и лишний повод для будущих ошибок.
- **`_get_cell_renderable` Size-колонки** (`proxy_data_table.py:53-80`) на каждый рендер ячейки
  делает лишнее чтение Arrow-скаляра и импорт `format_size` внутри функции. Замер: возврат
  готовых plain-строк вместо Rich `Text` ускоряет холодный рендер viewport всего на ~9%
  (35.9 vs 39.3 мс), поэтому как оптимизация не стоит риска потерять форматирование/ellipsis.
- **Per-cell стоимость Rich — потолок.** Любая полная перерисовка таблицы (сорт, фильтр,
  `set_data`) стоит ~67-73 мс на 40×7, из которых сама сортировка — 0.6-2.9 мс (20 000 строк).
  Поэтому «ускорять сортировку»/`push` в worker бессмысленно; выигрыш даёт только отказ от
  лишних перерисовок (п.1, п.3) и от блокирующего I/O (п.2, п.4).

## Что осталось непроверенным

- Абсолютные задержки на реальном терминале/драйвере (стенд headless; `pause()` добавляет ~21 мс).
- Полные сценарии приложения: переключение модулей (в `screen_lifecycle.py:145-150` заявлены
  600-1100 мс на mount), монтирование тел вкладок в `TabbedContentPanel`, диалоги проектов.
- `pro/`: клики в Scanner/Recon, кроме пути `_sort_table`; жизненный цикл их вкладок.
- `TextArea`: стоимость подсветки при фокусе/клике на больших телах, `RichLog(highlight=True)`
  и `max_lines=2000` при активном логе; поведение при 10k+ строк в логах.
- Tooltip при непрерывном движении: Textual прячет/перепоказывает его с задержкой
  (`screen.py:1564-1678`), fastdatatable дёргает `table.tooltip` на каждый ход; замеренной
  стоимости нет, но на реальном URL-тултипе в живом приложении я это не проверял.
- Внутренности Textual 8.2.8: `update_pointer_shape()` вызывается дважды на каждое движение
  (`screen.py:1651,1678`), `get_hover_widgets_at()` на каждый ход — это не код проекта,
  оптимизировать можно только патчем библиотеки.
- Поведение `_update_count`-отката на больших объёмах (100k+ строк) и вместе с prepend/trim:
  проверено на 2000 строк и на маленьком наборе корректности; нужен прогон тестов TUI.
- Windows-натив: замеры TUI сделаны в WSL; числа по буферу обмена для Windows получены
  системным Python, а не запущенным приложением.

## Как воспроизвести

```bash
# WSL, из корня репозитория
.venv/bin/python .claude/tmp/bench_append3.py    # п.1: append + scroll_end, baseline vs rollback
.venv/bin/python .claude/tmp/bench_click.py      # п.3/п.4: FileSelector, set_data, sort
.venv/bin/python .claude/tmp/bench_clip.py       # п.2: буфер обмена
.venv/bin/python .claude/tmp/bench_profile.py    # профиль append и холодного рендера ячеек
.venv/bin/python .claude/tmp/bench_sort.py       # сорт vs перерисовка
.venv/bin/python .claude/tmp/bench_cell2.py      # потолок per-cell стоимости
.venv/bin/python .claude/tmp/bench_hover.py      # ход мыши в таблице, tooltip on/off
.venv/bin/python .claude/tmp/bench_hover2.py     # вход курсора в таблицу, кэш-ключи
```

Перед внедрением п.1/п.3 прогнать `pytest tests/unit/tui -q` (в WSL, через `.venv/bin/python -m pytest`)
и добавить регресс-тесты, перечисленные в соответствующих разделах.
