# Chiral Terminal

A plain terminal with hidden edges. By default it's just your shell, full screen. **Ctrl+H** shows a
sheet with drawings of every key.

**Shift + arrows: the terminal station**

| Key | What it does |
|---|---|
| **Shift+→** | a new terminal split on the right, in the folder you are in; every press adds another |
| **Shift+←** | closes the last split (with no splits it does nothing; a split running a program stays open) |
| **Shift+↑** | command bar: commands, `@file`, `#ask the AI agent`, `1`–`9` window, or any shell command |
| **Shift+↓** (or mouse at the bottom edge) | window bar: every floating window, `1`–`9` jump, `t` tile, `h` hide all |

Splits share the width; the focused one has the bigger font. `exit` or **Ctrl+Shift+W** closes a split.

**Alt+Shift + arrows: places**

| Key | What it does |
|---|---|
| **Alt+Shift+←** | file tree on the left: enter open · `x` hex · `o` Nautilus · `t` shell here |
| **Alt+Shift+→** | Places on the right: your favorite folders and the folders Chiral was in lately. Enter or click moves the terminal you were in there (a new split opens if a program runs in it). **Add to favorites** adds the folder you are in; ✕ or Delete removes a favorite. Kept in `~/.config/chiral/places.json` |
| **Alt+Shift+↑ / ↓** | free for now |

- Sub-terminals and AI agent windows **float above everything**: the file tree, the main terminal and all
  columns.
- **Ctrl+Shift+T** opens a sub-terminal: a small terminal window inside the main one. Drag its title to
  move it, drag its corner to resize it, double-click the title to fill the screen. Its font follows its
  width (aiming for 80 columns); **Ctrl + / − / 0** pins or resets it. **Ctrl+Shift+W** closes it.
- Typing `nano`, `vim`, `less`, `man`, `htop`… in the **main** terminal opens it in a sub-terminal and
  gives the prompt straight back. `$EDITOR` waits for its window, so `git commit` works. Use
  `command nano file` to run it in place. In a sub-terminal, programs run where you type them.
- **Smart Shift+arrows:** while nano/vim/etc. run in the focused terminal, Shift+arrows go to them (text
  selection). **Ctrl+Shift+arrows** always reach Chiral.
- **Tree follows into the main terminal:** landing on a folder in the tree `cd`s the main terminal
  there (only when it sits at an empty prompt; nothing typed is touched). Files still open a preview.
- **Hidden files:** the **H** chip on the right of the top bar (next to the agent icons) shows or hides
  dotfiles in the tree. (The *H n* on the left is the count of binary files.)
- **Lock a preview:** tree previews have a lock in their title bar. Open lock = it follows your selection;
  click it (or press Space in the tree) and that window stays on its file (text, hex, image, video)
  while browsing opens a new preview beside it. Click a closed lock to make it follow again.
- **Images** (png, jpg, gif, svg, webp, …) open in a window with two tabs: **image** (the picture, fitted,
  with its size and format) and **hex**. Click the tabs in the title bar or press **Ctrl+Tab**.
- **Videos and audio** (mp4, mkv, webm, mov, avi, mp3, wav, ogg, flac, …) play inside a window with two
  tabs: **video** / **audio** (a player: play/pause, seek bar, time, mute) and **hex**. In the player:
  **Space** play/pause, **← / →** 5 s back/forward, **m** mute. The tree's preview shows the first frame,
  paused and silent. Uses GStreamer (installed on Ubuntu desktops).
- Binary files open in the hex viewer (`g` go to offset, `/` find bytes or `"text"`, `n` next, `q` quit).
- **AI agents:** Shift+↑ → `AI agent` (or `AI agent: claude` / `AI agent: codex`) opens the agent, already
  running, in a floating window in the folder you are in (`default_agent` under `[claude]` picks which).
  Agents start through bash, so tools installed with nvm are found. It watches your terminals: Chiral logs each finished command (and the output of failed ones) to a context
  file the agent reads. With `claude.watch = "auto"` a failed command is explained automatically by the
  agent you used last (never while you type in it). `#question` in the command bar or **Ctrl+Shift+E**
  go to that agent. Open as many agents as you like.
- **The bible:** when a Claude or Codex agent opens, Chiral asks *Do we have faith in the bible?*
  **Yes** creates the project's bible if needed, and the agent names every class it creates from it. The
  agent runs `bible name openTheFridge` and uses the code that comes back as the class name: `OTF`. If
  `OTF` is already taken (say by `OnTheFridge`), the next is `OTF_a`, then `OTF_b`. **No** opens a normal
  agent.
  - Each bible is a Markdown table, encrypted, at `~/.config/chiral/bibles/<project>_bible.md`. Its key
    is `~/.config/chiral/bible.key`.
  - Shift+↑ → `bibles` shows every map; `bible: <project>_bible` shows one.
  - `restart chiral` keeps each agent's answer.
  - While an agent with faith is open, a golden angel's halo floats above the Chiral logo.
- **Ctrl+←/→** moves focus: file tree → main terminal → floating windows → columns. The focused
  terminal's border lights up in the accent color; others have a gray border.
- **Ctrl+Shift+C / V** copy / paste.

## Android screen

While an Android phone is connected over adb (USB debugging on), the top bar shows **adb scrcpy**
next to N NC H. Click it (or Shift+↑ → "android screen") and the phone's screen opens in a floating
window, sized to the phone. The mouse drives the phone; point at its screen to type into it. The
**log** tab is scrcpy's own output. Closing the window stops scrcpy. With several phones, the chip
asks which one. Needs `adb` and `scrcpy`, on X11. When the pointer leaves the phone's screen, the
keyboard comes back to Chiral (so Ctrl+Shift+W closes it).

## Window programs inside Chiral

Typing `gitk` in a Chiral terminal opens gitk inside a floating window instead of on its own; its
**log** tab is its terminal output, and quitting gitk closes the window. The `embed` setting lists the
programs that open this way (X11).

## Transparency and strands

On CRT themes the picture tube runs on the graphics card (OpenGL, through EGL; nothing to install):
the terminal draws its text only when it changes, and the GPU does the phosphor fade, the curved glass,
the glow, scanlines, vignette and the moving strands behind the text. Without a usable GPU, or with
`gpu = false` (Settings → Appearance → CRT), the CPU draws it, with a calmer sway.

The **◐** slider in the top bar makes the window see-through (30–100%), for that window only; a restart
keeps it. Settings → Appearance → **Strand brightness** sets how visible the strands behind the text are
(`strands_strength`, 10–100; one strand per folder and file where you are).

Click the main terminal and the floating windows fade (to 30%) so you can see what you type under them;
click one and it is solid again. Settings → Appearance → **Floating windows while you type** sets how
faint (`see_through`, 10–100; 100 keeps them solid). Embedded program windows (gitk, the phone) stay solid.

**Tabs.** A fixed strip on the right holds the window's tabs. Each tab is its own instance inside the
one window: its own terminal, splits, floating windows, agents, folder and colours (theme, accent and
transparency in Settings apply to the tab you are in). Every tab shows as a live thumbnail, in its own
colours; click one to switch. The **+** tile under them opens a new tab in the folder you are in. Hover a
thumbnail for its **×** (or middle-click it) to close that tab; typing `exit` in a tab's main terminal
closes it too, and the last tab closes the window. **Ctrl+PageUp / Ctrl+PageDown** step through the tabs.
The window's title mixes every tab's folder: `Chiral [api · web · notes]`. Restart chiral brings every tab
back. Settings → Appearance → **Tabs** puts the strip on the left or hides it
(`tab_panel = "right"`, `"left"` or `"off"`).

## Team sessions

In **Settings → Team**, add the people who may join you (name + IP address) and tell them your address.
- **N** (top bar) turns sharing on for the folder you are in (e.g. `cd ~/work`, then N). Your team gets a
  **locked team terminal** there (a violet column): it sees only that folder and its sub-folders, never
  your home, keys, history or other programs (a bubblewrap sandbox with a clean environment; system
  tools are read-only). Your own terminals are not shared. `N · 2` shows how many are watching.
  Settings → Team → "What your team can reach" → "My own terminals" shares your real terminals instead
  (trusted people only).
- **NC** lists everyone on your list: ● sharing (with their terminals) or ○ not. Click a terminal to
  open it in a floating window: live, in colour, and what you type goes to them.
- **Buzz:** in a teammate's terminal window, click the bell in its title bar (or **Ctrl+Shift+B**): their
  Chiral shakes, the borders flash, the bell rings, and they get a notification if Chiral is not in front.
  At most one buzz per person every 2 seconds.
- Both sides must have each other on their lists. The traffic is **not encrypted**: use a trusted
  network or Tailscale. A firewall may need the port (default 47800) opened for your teammates.

## Command line

```
chiral .                  open here (reuses the running window)
chiral notes.txt          open a file in a sub-terminal ($EDITOR, binaries in hex)
chiral -f "make watch"    run a command in a new sub-terminal
chiral -x fw.bin          hex viewer
chiral open [PATH]        show in Nautilus
chiral settings           edit settings
chiral restart            restart on the latest code: windows, columns, terminals and agents come
                          back in their folders (Claude agents continue their conversation)
```

## Settings

Shift+↑ → `settings` (or `settings: appearance`, `settings: font`, …, or `chiral settings`) opens the settings window: theme cards with
live previews, accent colours, strands and animations, fonts and auto-sizing, tree and top-bar options,
AI agents and key behaviour. Every change applies at once and is saved to `~/.config/chiral/chiral.toml`
(still editable by hand: "Open settings file").

Themes, in three tabs under Settings → Appearance:

- **Dark**: Chiral Dark, Nord, Catppuccin Mocha, Tokyo Night, Everforest, Rosé Pine, Kanagawa, Gruvbox Dark,
  Solarized Dark, High Contrast.
- **Light**: Chiral Light, Catppuccin Latte, Gruvbox Light, Solarized Light.
- **CRT** (letters fade in like a picture tube, moving lines leave a short ghost, scanlines, and the picture
  bends like curved TV glass: **Glass curve** slider on the CRT tab, or `crt_bend = 0..20` in the settings file;
  tune the rest in `chiral/crt.py`):
  - *single-colour phosphor*: Green, Amber, White, Cyan, Plasma, Blue, Red, Violet, Lime, VFD Teal, Paper White,
    Rose, Ice (`crt`, `crt-amber`, ... `crt-ice` in the settings file);
  - *colour picture tube*: Arcade, Living-room TV, Synthwave, Sepia Newsreel (`crt-arcade`, `crt-trinitron`,
    `crt-synthwave`, `crt-sepia`).

Each brings its own accent (accent "theme"), or pick one.

## Install

```
./install.sh
```

Needs Python 3.8+, GTK 3 and VTE 2.91 (`gir1.2-vte-2.91`, preinstalled on Ubuntu desktops) and, for
the Claude panel, the `claude` CLI.
