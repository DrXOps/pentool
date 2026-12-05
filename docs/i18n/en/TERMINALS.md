# Terminal support

Pentool is a [Textual](https://github.com/Textualize/textual) TUI: it draws a character grid
with wide glyphs, box-drawing characters, true colour and mouse input, and repaints it many
times per second. The terminal you run it in matters.

**Kitty is our reference terminal on every platform — including Windows through WSL.** We
develop, measure and test the interface there. Other modern terminals work but are
secondary. Windows Terminal and the classic Linux terminals are not recommended: they belong
to the previous generation, can draw the TUI incorrectly and usually need manual tuning.

| Terminal | Status | Notes |
|---|---|---|
| **Kitty** (Linux, macOS, WSLg) | **Recommended — reference** | what we develop and test on: true colour, mouse, wide glyphs, Kitty keyboard protocol, fast frames |
| WezTerm | Supported, secondary | modern GPU terminal; works, but layout and latency differ from our reference |
| Alacritty | Supported, secondary | very fast; no tabs/splits of its own, and multiplexers add their own input latency |
| Ghostty | Likely fine, not tested by us | modern terminal; tell us if something renders wrong |
| iTerm2 (macOS) | Supported, secondary | modern; macOS only |
| Windows Terminal | **Not recommended** | older-generation terminal: box drawing, wide glyphs, true colour and mouse can render incorrectly, and it usually needs manual tuning |
| GNOME Terminal, xterm, konsole, tilix and other classic Linux terminals | **Not recommended** | same problems as Windows Terminal: legacy rendering, no wide-glyph/true-colour guarantees, manual tuning required |

## Why Kitty

Textual needs all of the following at once, and Kitty handles it natively:

- true colour and a large glyph repertoire (Nerd Font icons, emoji fallbacks);
- correct wide-glyph and box-drawing metrics — otherwise panels drift;
- mouse reporting and the Kitty keyboard protocol;
- a fast, tear-free repaint loop.

On our WSLg setup Kitty renders a 120×40 frame in **~6.7 ms** with the tuning below, versus
**~15 ms** with the stock defaults — twice the frame rate for free.

## Recommended `kitty.conf`

```conf
# ~/.config/kitty/kitty.conf
font_family      JetBrainsMono Nerd Font
font_size        12
# box drawing and block characters
symbol_map       U+2500-U+257F JetBrainsMono Nerd Font
# emoji
symbol_map       U+1F300-U+1FAFF Noto Color Emoji
# latency: measured 15 ms -> 6.7 ms per 120x40 frame on WSLg
input_delay      0.01   # seconds; the default 0.1 delays keyboard input up to 100 ms
repaint_delay    5      # milliseconds between frames; the default is 10
```

A Nerd Font is what draws the icons (buttons, badges, the 🧠 Smart generator). Both delay
values are optional but recommended.

## Install and launch

**Linux / macOS**

```bash
sudo apt install -y kitty        # Debian/Ubuntu
brew install --cask kitty        # macOS
kitty pentool
```

**Windows: WSL2 + Kitty, not Windows Terminal**

The TUI on Windows runs inside WSL2, but the terminal emulator must still be Kitty:

1. Install WSL2 and Ubuntu.
2. Inside the distro: `sudo apt install -y kitty`.
3. Launch Kitty from Windows — a shortcut or this command:
   ```powershell
   wsl.exe -d Ubuntu --cd ~ -e env -u WAYLAND_DISPLAY kitty
   ```
   (`-u WAYLAND_DISPLAY` makes Kitty use WSLg's X11 path, which is what we test.)
4. Run `pentool` **inside that Kitty window**. Do not run Pentool through Windows Terminal or
   the PowerShell console: the TUI may render incorrectly there.

Fonts, the UTF-8 locale and the WSL clipboard are covered in
[Running on Windows via WSL2](INSTALLATION.md#running-on-windows-via-wsl2).

## If something looks wrong

| Symptom | Cause | Fix |
|---|---|---|
| Frames of `?` or `+---+` | no UTF-8 locale | `export LANG=en_US.UTF-8` |
| Wide frames, layout drifts | font lacks box-drawing glyphs | install a Nerd Font (above) |
| Icons as squares | no emoji/Nerd font | install the fonts, or switch **Settings → Interface → Panel icons** to `ascii` |
| No or wrong colours | 8-colour terminal | use Kitty (true colour) |
| Keyboard feels laggy | terminal input delay | `input_delay 0.01` in `kitty.conf` |

More setup details: [Installation](INSTALLATION.md).
