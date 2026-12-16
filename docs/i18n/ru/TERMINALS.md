# Поддержка терминалов

Pentool — это TUI на [Textual](https://github.com/Textualize/textual): он рисует сетку
символов с широкими глифами, псевдографикой, true color и мышью и перерисовывает её много
раз в секунду. Терминал, в котором вы его запускаете, имеет значение.

**Kitty, Alacritty и WezTerm — наши эталонные терминалы на всех платформах, включая
Windows через WSL.** В них мы разрабатываем, замеряем и тестируем интерфейс. Ghostty
работает, но на WSLg у него две особенности (ниже) и он остаётся второстепенным.
Windows Terminal и классические Linux-терминалы не рекомендуются: это терминалы
предыдущего поколения — они могут рисовать TUI неправильно и обычно требуют ручной
настройки.

| Терминал | Статус | Комментарий |
|---|---|---|
| **Kitty** (Linux, macOS, WSLg) | **Рекомендуется — эталон** | на нём разрабатываем и тестируем: true color, мышь, широкие глифы, клавиатурный протокол Kitty, быстрые кадры |
| **Alacritty** (Linux, macOS, WSLg) | **Рекомендуется — эталон** | самый быстрый полный кадр в нашем тесте; своих вкладок/сплитов нет, поэтому мультиплексоры добавляют задержку ввода |
| **WezTerm** (Linux, macOS, WSLg) | **Рекомендуется — эталон** | современный GPU-терминал; на кадрах и вводе не уступает Kitty; OSC 52 работает, как только окно создано |
| Ghostty | Поддерживается, на WSLg второстепенный | сценарий прошёл, но под WSLg X11 игнорирует размер окна (ограничивается 108×40), а первый клик только активирует окно; нативно работает нормально |
| iTerm2 (macOS) | Поддерживается, второстепенный | современный; только macOS — на macOS не тестировался |
| Windows Terminal | **Не рекомендуется** | терминал предыдущего поколения: рамки, широкие глифы, true color и мышь могут рисоваться неправильно, обычно требует ручной настройки |
| GNOME Terminal, xterm, konsole, tilix и другие классические Linux-терминалы | **Не рекомендуется** | те же проблемы, что у Windows Terminal: устаревший рендеринг, нет гарантий широких глифов и true color, нужна ручная настройка |

## Почему эти три

Textual нужно всё сразу, и эталонные терминалы умеют это нативно:

- true color и большой набор глифов (иконки Nerd Font, fallback для эмодзи);
- правильные метрики широких глифов и псевдографики — иначе панели «съезжают»;
- мышь и клавиатурный протокол Kitty;
- быстрый цикл перерисовки без разрывов.

Наши замеры на WSLg (сетка 120×40, полные 256-цветные кадры, медиана из 3 прогонов,
X11-путь):

| | Kitty 0.45 | Alacritty 0.16.1 | WezTerm 20240203 | Ghostty 1.3 |
|---|---|---|---|---|
| пустой кадр | 1.65 мс | 1.17 мс | 1.71 мс | 4.46 мс (108×40) |
| кадр с текстом | 3.93 мс | 2.54 мс | 4.14 мс | 7.26 мс (108×40) |
| ширины глифов | 1/1/2/1/2/1 | 1/1/2/1/2/1 | 1/1/2/1/2/1 | 1/1/2/1/2/1 |

(колонки: ASCII / рамки / CJK широкий / Nerd Font / эмодзи / ✓). Все четыре сообщают
`COLORTERM=truecolor`, отвечают на запрос клавиатурного протокола Kitty и шлют
SGR-события мыши.

## Рекомендуемые конфиги

`~/.config/kitty/kitty.conf`:

```conf
font_family      JetBrainsMono Nerd Font
font_size        12
# рамки и блочные символы
symbol_map       U+2500-U+257F JetBrainsMono Nerd Font
# эмодзи
symbol_map       U+1F300-U+1FAFF Noto Color Emoji
# миллисекунды между кадрами; дефолт 10
repaint_delay    5
```

`~/.config/alacritty/alacritty.toml`:

```toml
[window]
dimensions = { columns = 120, lines = 40 }

[font]
size = 12

[font.normal]
family = "JetBrainsMono Nerd Font"

[selection]
save_to_clipboard = true
```

`~/.config/wezterm/wezterm.lua`:

```lua
local wezterm = require 'wezterm'
local config = wezterm.config_builder()
config.font = wezterm.font_with_fallback({ 'JetBrainsMono Nerd Font', 'Noto Color Emoji' })
config.font_size = 12.0
config.initial_cols = 120
config.initial_rows = 40
config.enable_kitty_keyboard = true
return config
```

`~/.config/ghostty/config`:

```conf
font-family = JetBrainsMono Nerd Font
font-size = 12
window-width = 120
window-height = 40
```

Иконки (кнопки, бейджи, 🧠 Smart-генератор) рисует Nerd Font. `input_delay` в
`kitty.conf` — в **миллисекундах** (дефолт 3); старое `0.01` из прежней документации
Kitty отклонял как не целое число.

## Установка и запуск

**Linux / macOS**

```bash
sudo apt install -y kitty        # Debian/Ubuntu
brew install --cask kitty        # macOS
kitty pentool
```

**Windows: WSL2 + эталонный терминал, а не Windows Terminal**

TUI на Windows работает внутри WSL2, но эмулятор терминала всё равно должен быть из
Kitty, Alacritty или WezTerm:

1. Установите WSL2 и Ubuntu.
2. Внутри дистрибутива: `sudo apt install -y kitty` (или `alacritty`, или `.deb` WezTerm).
3. Запускайте терминал из Windows — ярлыком или командой:
   ```powershell
   wsl.exe -d Ubuntu --cd ~ -e env -u WAYLAND_DISPLAY kitty
   ```
   (`-u WAYLAND_DISPLAY` заставляет терминал использовать X11-путь WSLg — именно его мы тестируем.)
4. Запускайте `pentool` **внутри этого окна терминала**. Не запускайте Pentool через Windows
   Terminal или консоль PowerShell: TUI там может рисоваться неправильно.

На машине владельца лаунчеры и ярлыки на рабочем столе —
`C:\Users\DocX\WSL\launch-<terminal>.vbs` + `<terminal>-ubuntu.ico` и
`<Terminal> (Ubuntu).lnk` — по одному на терминал.

Шрифты, UTF-8 локаль и буфер обмена WSL — в разделе
[Запуск на Windows через WSL2](INSTALLATION.md#запуск-на-windows-через-wsl2).

## Если что-то выглядит неправильно

| Симптом | Причина | Лечение |
|---|---|---|
| Рамки из `?` или `+---+` | нет UTF-8 локали | `export LANG=en_US.UTF-8` |
| Рамки двойной ширины, вёрстка едет | в шрифте нет глифов рамок | установите Nerd Font (выше) |
| Иконки квадратиками | нет emoji/Nerd шрифта | поставьте шрифты или переключите **Settings → Interface → Panel icons** на `ascii` |
| Нет цветов или они неверные | 8-цветный терминал | используйте эталонный терминал (true color) |
| Клавиатура «тормозит» | задержка ввода терминала | `input_delay 1` в `kitty.conf` (миллисекунды) |
| Окно Ghostty не 120×40 на WSLg | известная особенность WSLg X11 | используйте Kitty/Alacritty/WezTerm или примите 108×40 |

Подробности установки: [Установка](INSTALLATION.md).
