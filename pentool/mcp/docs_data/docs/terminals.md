# Terminal support

Pentool is a [Textual](https://github.com/Textualize/textual) TUI: it draws a character grid
with wide glyphs, box-drawing characters, true colour and mouse input, and repaints it many
times per second. The terminal you run it in matters.

**Kitty, Alacritty and WezTerm are our reference terminals on every platform — including
Windows through WSL.** We develop, measure and test the interface in them. Ghostty works
and is supported, but on WSLg it has two quirks (below) and stays secondary. Windows
Terminal and the classic Linux terminals are not recommended: they belong to the previous
generation, can draw the TUI incorrectly and usually need manual tuning.

| Terminal | Status | Notes |
|---|---|---|
| **Kitty** (Linux, macOS, WSLg) | **Recommended — reference** | what we develop and test on: true colour, mouse, wide glyphs, Kitty keyboard protocol, fast frames |
| **Alacritty** (Linux, macOS, WSLg) | **Recommended — reference** | fastest full-frame throughput in our test; no tabs/splits of its own, so multiplexers add their own input latency |
| **WezTerm** (Linux, macOS, WSLg) | **Recommended — reference** | modern GPU terminal; matches Kitty on frames and input; OSC 52 clipboard works once the window exists |
| Ghostty | Supported, secondary on WSLg | passed the scenario, but under WSLg X11 ignores the requested window size (caps at 108×40) and the first click only activates its window; works natively elsewhere |
| iTerm2 (macOS) | Supported, secondary | modern; macOS only — not tested on macOS |
| Windows Terminal | **Not recommended** | older-generation terminal: box drawing, wide glyphs, true colour and mouse can render incorrectly, and it usually needs manual tuning |
| GNOME Terminal, xterm, konsole, tilix and other classic Linux terminals | **Not recommended** | same problems as Windows Terminal: legacy rendering, no wide-glyph/true-colour guarantees, manual tuning required |

## Why these three

Textual needs all of the following at once, and the reference terminals handle it natively:

- true colour and a large glyph repertoire (Nerd Font icons, emoji fallbacks);
- correct wide-glyph and box-drawing metrics — otherwise panels drift;
- mouse reporting and the Kitty keyboard protocol;
- a fast, tear-free repaint loop.

Our WSLg measurements (120×40 grid, 256-colour full frames, median of 3 runs; X11 path):

| | Kitty 0.45 | Alacritty 0.16.1 | WezTerm 20240203 | Ghostty 1.3 |
|---|---|---|---|---|
| blank frame | 1.65 ms | 1.17 ms | 1.71 ms | 4.46 ms (108×40) |
| text frame | 3.93 ms | 2.54 ms | 4.14 ms | 7.26 ms (108×40) |
| glyph widths | 1/1/2/1/2/1 | 1/1/2/1/2/1 | 1/1/2/1/2/1 | 1/1/2/1/2/1 |

(columns: ASCII / box drawing / CJK wide / Nerd Font / emoji / ✓). All four report
`COLORTERM=truecolor`, answer the Kitty keyboard protocol and report SGR mouse clicks.

## Recommended configs

`~/.config/kitty/kitty.conf`:

```conf
font_family      JetBrainsMono Nerd Font
font_size        12
# box drawing and block characters
symbol_map       U+2500-U+257F JetBrainsMono Nerd Font
# emoji
symbol_map       U+1F300-U+1FAFF Noto Color Emoji
# milliseconds between frames; the default is 10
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

A Nerd Font is what draws the icons (buttons, badges, the 🧠 Smart generator).
`input_delay` in `kitty.conf` is in **milliseconds** (default 3); the old `0.01`
from earlier docs was rejected by kitty as not an integer.

## Install and launch

**Linux / macOS**

```bash
sudo apt install -y kitty        # Debian/Ubuntu
brew install --cask kitty        # macOS
kitty pentool
```

**Windows: WSL2 + a reference terminal, not Windows Terminal**

The TUI on Windows runs inside WSL2, but the terminal emulator must still be one of
Kitty, Alacritty or WezTerm:

1. Install WSL2 and Ubuntu.
2. Inside the distro: `sudo apt install -y kitty` (or `alacritty`, or the WezTerm `.deb`).
3. Launch the terminal from Windows — a shortcut or this command:
   ```powershell
   wsl.exe -d Ubuntu --cd ~ -e env -u WAYLAND_DISPLAY kitty
   ```
   (`-u WAYLAND_DISPLAY` makes the terminal use WSLg's X11 path, which is what we test.)
4. Run `pentool` **inside that terminal window**. Do not run Pentool through Windows
   Terminal or the PowerShell console: the TUI may render incorrectly there.

On the owner's Windows machine the launchers and desktop shortcuts are
`C:\Users\DocX\WSL\launch-<terminal>.vbs` + `<terminal>-ubuntu.ico` and
`<Terminal> (Ubuntu).lnk` on the desktop — one per terminal.

Fonts, the UTF-8 locale and the WSL clipboard are covered in
[Running on Windows via WSL2](INSTALLATION.md#running-on-windows-via-wsl2).

## If something looks wrong

| Symptom | Cause | Fix |
|---|---|---|
| Frames of `?` or `+---+` | no UTF-8 locale | `export LANG=en_US.UTF-8` |
| Wide frames, layout drifts | font lacks box-drawing glyphs | install a Nerd Font (above) |
| Icons as squares | no emoji/Nerd font | install the fonts, or switch **Settings → Interface → Panel icons** to `ascii` |
| No or wrong colours | 8-colour terminal | use a reference terminal (true colour) |
| Keyboard feels laggy | terminal input delay | `input_delay 1` in `kitty.conf` (milliseconds) |
| Ghostty window not 120×40 on WSLg | known WSLg X11 quirk | use Kitty/Alacritty/WezTerm, or accept 108×40 |

More setup details: [Installation](INSTALLATION.md).
