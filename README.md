# Spacekeeper

Named workspaces that remember their windows.

Give each Hyprland workspace a job (Work, Personal, a client, Social) and
Spacekeeper remembers what belongs there: which browser profile with which
tabs, which apps, and how the windows are grouped with **Super+G**. After a
reboot, one click opens all of it, each on its own workspace. Apps you pin
always land on their space, wherever you launch them from.

![The Spacekeeper panel: a list of spaces with open, reset and snapshot buttons](preview.png)

## Install

```bash
omarchy plugin add https://github.com/uaziz1/omarchy-spacekeeper.git --enable
```

Then put the widget on the bar next to the workspace numbers:

```bash
omarchy bar move io.github.uaziz1.spacekeeper --after omarchy.workspaces
```

Requirements: Omarchy with the Quickshell shell and Hyprland's Lua config
(Omarchy 4.5+). Python 3 comes with Omarchy; nothing else is needed.
Optional: if the `wtype` package is installed, "Reopen fresh" confirms a
browser's "close all tabs?" dialog for you; without it you click Close.
Spacekeeper never installs anything itself.

## Use

1. Arrange your workspaces the way you like them: browser windows with the
   tabs you want, apps, Super+G groups.
2. Click the Spacekeeper icon on the bar and press **Save all**. Every
   workspace with windows becomes a space. Rename them with 󰏫 in the
   panel; "Workspace 6" becomes "Terminals".
3. After a reboot, press **Open all** (or turn on `open_at_login`).

The bar shows the name of the space you are on (an hourglass while Spacekeeper is busy). With more than one monitor, the panel groups spaces under each monitor's name. In the panel:

| | |
|---|---|
| Click a space | go to it, and open it if it isn't open |
| Drag a space by 󰆾 onto another (a line shows where it lands) | it moves there and the ones in between shift along one place, open windows and all |
| Shift + drag (a box marks the other space) | swap just the two; nothing else moves |
| Ctrl+↑/↓ | move the selected space up or down one place |
| 󰏫 next to the name (or r) | rename: type, Enter to save, Esc to cancel |
| *Workspace 8 · not saved* | a workspace with windows that isn't a space yet: 󰄀 saves it, 󰏫 names and saves it |
| 󰑓 Reopen fresh (press twice) | close that space's windows and open them again, with exactly the saved tabs |
| 󰆓 Save | remember what is open on that space now |
| 󰆴 Delete (press twice) | forget the space; its windows stay open and the workspace shows as not saved. History can bring it back |
| Open all / Save all / History | as it says; 󰈙 at the right opens the config file in your editor |

### History

Every snapshot, rename, move, swap, delete and restore saves the previous setup as
a version (the last 30 are kept). Moves, swaps, renames and naming a newly saved
space within a minute of each other count as one version, and a snapshot that changes
nothing doesn't use one up. **History** in the panel lists the versions
with the time, what produced each one and what restoring it would change
("Restoring: Work 4→3 · +Notes"); **Restore** (press twice) brings one back. Restoring saves the
current setup first, so you can undo a restore the same way. With **Move
open windows too** on, open windows move back to the workspaces they had in
that version; off, only the saved setup changes.

```bash
spacekeeper history                  # the same list in a terminal
spacekeeper restore 3                # the third newest version
spacekeeper restore 3 --keep-windows
omarchy-shell spacekeeper history
```

Keyboard, everywhere in the panel:

| Key | Spaces view | History view |
|---|---|---|
| ↑ / ↓ | move between rows, and down into the buttons at the bottom | move between the option and the versions |
| ← / → | move between a row's actions (open, rename, reset, save, delete) or the bottom buttons | |
| Enter / Space | do the selected action | toggle the option, or restore |
| r / s / f / d (or Del) | rename / save / reopen fresh / delete the selected space | |
| Ctrl+↑ / ↓ | move the selected space up or down one place | |
| Esc | close | back to Spaces |

Reopen fresh, Delete and Restore ask for a second press ("Close & reopen?", "Delete?", "Restore?") before they do anything.

Right-click the bar icon to open the History.

### Pinning

Add window classes to a space's `pin` list and they always open there, and
take you there (set `follow_pinned = false` to stay where you are). Find a
window's class with `hyprctl activewindow`.

### Commands

```bash
omarchy-shell spacekeeper upAll              # open every space
omarchy-shell spacekeeper up Work              # open one space (name or number)
omarchy-shell spacekeeper reset Work
omarchy-shell spacekeeper snapshot Work
omarchy-shell spacekeeper snapshotAll
omarchy-shell spacekeeper rename Work "Client work"
omarchy-shell spacekeeper move Work 1            # Work to 1, the others shift along
omarchy-shell spacekeeper swap Work Personal     # trade just the two (a bare number works too)
omarchy-shell spacekeeper remove Notes           # delete a space (its windows stay open)
omarchy-shell spacekeeper panel              # the panel on the focused monitor, e.g. for a key binding
```

The engine also runs on its own, with readable output and a dry run:

```bash
alias spacekeeper=~/.config/omarchy/plugins/io.github.uaziz1.spacekeeper/bin/spacekeeper
spacekeeper list
spacekeeper snapshot --print
```

A key for the panel, in `~/.config/hypr/bindings.lua` (pick a free key; check with
`omarchy menu keybindings --print`):

```lua
o.bind("SUPER + CTRL + P", "Spacekeeper", "omarchy-shell spacekeeper panel")
```

Omarchy menu entries, in `~/.config/omarchy/extensions/omarchy-menu.jsonc`:

```jsonc
"spacekeeper": {"icon":"󰕰","label":"Spaces"},
"spacekeeper.open": {"icon":"󰐊","label":"Open all spaces","action":"omarchy-shell spacekeeper upAll"},
"spacekeeper.snapshot": {"icon":"󰆓","label":"Save all spaces","action":"omarchy-shell spacekeeper snapshotAll"},
"spacekeeper.panel": {"icon":"󰕰","label":"Show spaces","action":"omarchy-shell spacekeeper panel"},
```

## Config

`~/.config/omarchy/spacekeeper.toml`. Saving writes it (keeping the last
30 versions as `spacekeeper.toml.bak.<time>`), and it is plain TOML if you
want to tidy it by hand. Save and the panel's rename, move, swap and delete
rewrite the file: your settings and any extra keys are kept, comments are
not.

```toml
[settings]
open_at_login = false        # open every space when you log in
follow_pinned = true         # a pinned app takes you to its space

[[space]]
name = 'Work'
workspace = 2                # workspace number on its monitor (1-10)
monitor = ''                 # optional: monitor name or description
pin = ['^Slack$']            # window classes that always open here

  [[space.group]]            # one Super+G group; its windows become tabs
  name = 'Work'

    [[space.group.window]]
    browser = 'brave'        # brave, chromium, chrome, edge or vivaldi
    profile = 'Work'         # the profile's name in the browser
    tabs = [
      'https://mail.google.com/',
      'https://calendar.google.com/',
    ]

    [[space.group.window]]
    app = 'slack'            # command that starts it
    class = '^Slack$'        # its window class (regex)

    [[space.group.window]]
    app = 'foot'
    class = '^foot$'
    new = true               # always start a fresh one (terminals); false = single-instance
    # cwd = '/path/to/dir'   # optional working directory for relative commands
```

Saving keeps the exact page you were on (a specific email or calendar
week, say), unless a saved tab has redirected to an SSO or login page, in
which case the previous URL is kept. Change saved URLs to home pages if you
prefer. When saving removes entries from a space, the result says which ones
were dropped (and History lets you bring them back).

## How it works

- **Opening a space**: Spacekeeper goes to the workspace, starts windows
  (non-conflicting apps in a group launch together and group in the config's
  order; a cold-started browser settles before the next window of the same
  browser starts). Commands that fail immediately report the error right away,
  and commands that exit without opening a window stop waiting after a short
  grace period instead of waiting the full timeout. A space with any of its
  windows already
  open is left alone, and an app that is already running elsewhere is moved
  there rather than started twice (unless `new = true`).
- **Saving apps**: Spacekeeper resolves relaunch commands in order of trust —
  known patterns (Sweeflow, Chromium-family PWAs and web apps), matching
  `.desktop` files, packaging/server hints (AppImage, Flatpak, Snap, Steam,
  `foot --server`, `emacs --daemon`), and finally a validated `/proc` command
  line (recording `cwd` for relative commands). Transient dialogs (like
  `hyprland-dialog`, portals and polkit prompts) are skipped, and
  multi-window single-process apps keep all of their windows.
- **Browsers**: each window is started with `--profile-directory` and
  `--new-window <tabs>`, so your existing profiles keep their logins.
  Chromium-based browsers only for now (Brave, Chromium, Chrome, Edge,
  Vivaldi). Saving reads the tabs from the browser's own session file
  (read only) and matches windows by their titles. If a browser's *On
  startup* setting is *Continue where you left off* (Brave's default), a
  cold start after a clean close can restore the previous tabs alongside
  Spacekeeper's, doubling them — set *On startup* to *Open the New Tab
  page* to avoid that. Spacekeeper warns when saving a window with
  repeated tabs.
- **Reset** never kills the browser: one browser process serves all your
  profiles and workspaces. It closes the space's windows and, if the
  browser asks "close all tabs?", confirms with Enter (with `wtype`) or
  waits for you.
- **Pinning** is done by the plugin's service watching for new windows;
  Spacekeeper does not edit your Hyprland config. A pinned window can show
  for a moment where it was launched before it moves.
- **Moving and swapping** renumber whole workspaces in Hyprland
  (`workspace.change_id`), so windows and their arrangement go along. A
  move is a chain of swaps with each neighbour in turn.
- **Saving after windows moved**: a space follows its windows to another
  workspace when at least half of the windows that identify it are there:
  browser windows (same profile, at least half the saved tabs) and apps
  without `new = true` (such as web apps or single-instance apps in your
  config). Terminals and other `new = true` apps don't count, so a space
  that holds only a terminal stays put, and a terminal on another workspace
  is saved as its own space.
- **Monitors**: workspace numbers follow Omarchy's per-monitor numbering, so
  `workspace = 2` is the second workspace on that space's monitor.

Nothing is sent anywhere. Spacekeeper reads Hyprland's window list, your
browser's local session files and its own config, and keeps the saved config,
backups and history file owner-only (`0600`).

Compared with *Workspace Presets*: that plugin sets window limits and tiling
layouts per workspace and restores apps by position. Spacekeeper is about
what is on a workspace: named spaces, browser profiles with exact tabs,
window groups, and pinning.

## Limits

- Firefox isn't supported yet.
- A terminal comes back empty: Spacekeeper can start it, not restore what
  was running in it.
- Split sizes aren't saved; the workspace's layout arranges the groups.
- Links clicked in other apps open in your default browser profile, which
  may be on another workspace.

## Development

```bash
python3 -m unittest discover tests     # engine tests against a fake Hyprland
```

## Remove

```bash
omarchy plugin remove io.github.uaziz1.spacekeeper
```

Your config stays in `~/.config/omarchy/spacekeeper.toml`; delete it (and
its `.bak` files) if you don't want it. Remove any key binding or menu
entries you added.

## License

MIT
